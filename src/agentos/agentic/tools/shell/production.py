"""Which production-impacting actions a shell command performs, for Code mode's confirmation guard.

The guard used to search the command text for the words deploy/release/publish. That blocked read-only
commands that merely mention them (``grep deploy deploy.yml``, a commit message saying "deploy") and let
riskier ones through (SQL sent to a production database over the Supabase Management API). This module
classifies by effect instead: it reads each simple command the shell would run, finds the program (behind
``npx``, ``sudo``, ``env`` and similar wrappers) and its subcommand, and reports what that does.

Commands hidden one level down are classified too: the string a nested shell runs (``bash -c "npm
publish"``, ``pwsh -Command``, ``eval``) and command substitutions (``$(...)``, backticks). Here-document
bodies are data (a commit message), never commands. Only a command too large to analyse falls back to a few
multi-word patterns. A single word is never enough.
"""
from __future__ import annotations

import re
import shlex
from dataclasses import dataclass
from pathlib import Path

from agentos.permissions.powershell import analyze_for
from agentos.permissions.shell import default_shell

KIND_LABELS = {
    "deploy": "Deploy em produção",
    "publish": "Publicação de pacote/imagem",
    "release": "Release ou workflow remoto",
    "infra": "Mudança de infraestrutura",
    "db_write": "Escrita no banco de produção",
    "credentials": "Leitura de credenciais de produção",
}


# The only words a label may carry: program names, subcommands and fixed phrases this module writes. A word from the
# command that is not here (a flag value such as ``--token X``, a project id, a function or script name) never reaches
# a label, so neither the audit event, the approval card nor the message to the model can carry a secret through it.
_DETAIL_VOCAB = frozenset("""
supabase vercel vc netlify ntl firebase fly flyctl wrangler railway heroku gcloud az aws terraform tofu terragrunt pulumi
cdk serverless sls sam eb copilot kamal sst amplify capistrano cap eas expo kubectl oc helm docker podman npm pnpm yarn bun
cargo twine uv poetry flit hatch vsce ovsx gem dotnet nuget mvn gradle gh make just task mage invoke rake grunt gulp nx turbo
psql pgcli mysql mariadb mycli sqlcmd mongosh mongo cockroach usql turso script
functions deploy delete db push reset migration up repair secrets set unset projects api-keys promote rollback redeploy
remove rm env add env:set env:unset sites:delete firestore:delete database:set database:update database:push
database:remove functions:delete scale apps machine machines destroy publish pages versions secret put d1 execute
migrations --remote --prod variables variable down releases:rollback config:set config:unset ps:scale pg:reset
apps:destroy container:release container:push builds submit deployment create keyvault show access run app compute
instances services sql container clusters storage buckets beta alpha webapp functionapp group containerapp staticwebapp
cloudformation create-stack update-stack delete-stack lambda update-function-code update-function-configuration
publish-version delete-function ecs update-service delete-service start-job start-deployment elasticbeanstalk
update-environment terminate-environment cloudfront create-invalidation s3 sync cp mv para bucket rb secretsmanager
get-secret-value ssm get-parameter get-parameters get-parameters-by-path apply import run-all state update stack
terminate install upgrade uninstall replace patch edit rollout restart undo buildx compose unpublish deprecate yank owner upload
release release:perform workflow shell em host remoto via management api chaves/segredos post put patch na rest do
""".split())


def safe_detail(detail: str) -> str:
    """``detail`` keeping only the words of ``_DETAIL_VOCAB`` (case-insensitive): never text taken from the command."""
    return " ".join(word for word in str(detail or "").split() if word.lower() in _DETAIL_VOCAB)


@dataclass(frozen=True, slots=True)
class ProductionAction:
    kind: str
    detail: str
    segment: str

    @property
    def label(self) -> str:
        """The action type and a detail drawn only from a fixed vocabulary (safe for audit, card and model message)."""
        detail = safe_detail(self.detail)
        kind = KIND_LABELS.get(self.kind, "Ação de produção")
        return f"{kind} ({detail})" if detail else kind


_WRAPPERS = frozenset({
    "sudo", "time", "nohup", "env", "command", "exec", "call", "&", "npx", "bunx", "pnpx", "uvx", "doas",
    "xargs", "timeout", "nice", "watch", "start-process",
})
_NESTED = frozenset({"sh", "bash", "zsh", "dash", "ksh", "fish", "cmd", "powershell", "pwsh", "eval", "invoke-expression", "iex"})
_NESTED_FLAGS = frozenset({"-c", "/c", "/k", "-command", "-encodedcommand"})
_MAX_DEPTH = 3
_WRAPPER_PAIRS = {
    ("pnpm", "dlx"), ("pnpm", "exec"), ("yarn", "dlx"), ("yarn", "exec"), ("npm", "exec"), ("bun", "x"),
    ("uv", "run"), ("poetry", "run"), ("pipenv", "run"), ("pdm", "run"), ("hatch", "run"), ("rye", "run"),
    ("dotenv", "--"),
}
_SCRIPT_RUNNERS = frozenset({"node", "python", "python3", "py", "bash", "sh", "zsh", "pwsh", "powershell", "deno", "bun", "tsx", "ts-node", "ruby", "php"})
_TASK_RUNNERS = frozenset({"make", "just", "task", "mage", "invoke", "rake", "grunt", "gulp", "nx", "turbo"})
_SENSITIVE_NAME = re.compile(r"(?:^|[:_\-./])(deploy|release|publish)(?:$|[:_\-.])", re.IGNORECASE)
_PROD_NAME = re.compile(r"(?:^|[:_\-])(prod|production)$", re.IGNORECASE)
_SQL_CLIENTS = frozenset({"psql", "pgcli", "mysql", "mariadb", "mycli", "sqlcmd", "mongosh", "mongo", "cockroach", "usql"})
_HTTP_CLIENTS = frozenset({"curl", "wget", "http", "https", "xh", "invoke-webrequest", "invoke-restmethod", "iwr", "irm"})
_LOCAL_HOSTS = re.compile(r"^(localhost|127\.\d+\.\d+\.\d+|::1|\[::1\]|0\.0\.0\.0|host\.docker\.internal|db|postgres|mysql)$", re.IGNORECASE)
_READ_ONLY_SQL_START = frozenset({"select", "with", "explain", "show", "describe", "desc", "values", "table", "\\d", "\\dt", "\\l"})
_SQL_WRITE_WORDS = re.compile(r"\b(insert|update|delete|merge|upsert|into)\b", re.IGNORECASE)

# Multi-word patterns scanned over a command the analysis cannot fully read (nested shells, substitutions).
_FALLBACK_PATTERNS: tuple[tuple[re.Pattern[str], str, str], ...] = tuple(
    (re.compile(pattern, re.IGNORECASE), kind, detail)
    for pattern, kind, detail in (
        (r"\bsupabase\s+(?:\S+\s+)*?functions\s+(deploy|delete)\b", "deploy", "supabase functions"),
        (r"\bsupabase\s+(?:\S+\s+)*?db\s+push\b", "db_write", "supabase db push"),
        (r"\bvercel\b[^\n;|&]*\s--prod\b", "deploy", "vercel --prod"),
        (r"\b(?:vercel|netlify|firebase|flyctl|fly|wrangler|railway|cdk|serverless|sls|sam|eb|copilot|kamal|sst)\s+(?:\S+\s+)*?deploy\b", "deploy", "deploy"),
        (r"\b(?:npm|pnpm|yarn|bun|cargo|uv|poetry|twine|flit|hatch|vsce|ovsx)\s+(?:\S+\s+)*?(publish|upload)\b", "publish", "publish"),
        (r"\b(?:docker|podman)\s+push\b", "publish", "docker push"),
        (r"\b(?:terraform|tofu|terragrunt)\s+(?:\S+\s+)*?(apply|destroy)\b", "infra", "terraform"),
        (r"\bpulumi\s+(?:\S+\s+)*?(up|destroy)\b", "infra", "pulumi"),
        (r"\bkubectl\s+(?:\S+\s+)*?(apply|delete|replace|patch|rollout|scale)\b", "infra", "kubectl"),
        (r"\bhelm\s+(?:\S+\s+)*?(install|upgrade|uninstall|rollback)\b", "infra", "helm"),
        (r"\bgh\s+release\s+(create|delete|upload|edit)\b", "release", "gh release"),
        (r"api\.supabase\.com/v1/projects/[^/\s\"']+/database/(query|migrations)", "db_write", "Supabase Management API"),
    )
)


def _program(word: str) -> str:
    name = re.split(r"[\\/]", word.strip("\"'"))[-1].lower()
    for suffix in (".exe", ".cmd", ".bat", ".ps1"):
        name = name.removesuffix(suffix)
    return name


def _words(segment: str, dialect: str) -> list[str]:
    try:
        words = shlex.split(segment, posix=dialect == "posix")
    except ValueError:
        words = segment.split()
    return [word.strip("\"'") if dialect != "posix" else word for word in words]


def _unwrap(words: list[str]) -> list[str]:
    """Drop env assignments and wrappers (sudo, npx, pnpm dlx, uv run...) in front of the real program."""
    index = 0
    while index < len(words):
        word = words[index]
        program = _program(word)
        if re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", word):
            index += 1
            continue
        if program in _WRAPPERS:
            index += 1
            while index < len(words) and words[index].startswith("-"):
                index += 1
            continue
        if index + 1 < len(words) and (program, words[index + 1].lower()) in _WRAPPER_PAIRS:
            index += 2
            while index < len(words) and words[index].startswith("-") and words[index] != "--":
                index += 1
            if index < len(words) and words[index] == "--":
                index += 1
            continue
        break
    return words[index:]


# Global flags of the deploy/publish CLIs that take a value. Their value is not a subcommand: without skipping it,
# ``fly --access-token X deploy`` read ``x`` as the subcommand, missed the deploy and put the token in the label.
_VALUE_FLAGS = frozenset({
    "-t", "--token", "--access-token", "--access-token-file", "--api-token", "--api-key", "--auth", "--auth-token",
    "--scope", "--team", "--project", "--project-id", "--project-ref", "--subscription", "--profile", "--region",
    "--otp", "-var", "--var", "-var-file", "--var-file", "--kube-token", "--kubeconfig", "--context", "--namespace", "-n",
    "--password", "-p", "--username", "-u", "--app", "-a", "--site", "--account", "--org", "--organization",
    "--registry", "--repo", "-r", "--config", "--cwd", "--env-file", "--impersonate-service-account", "--resource-group",
    "-g", "--zone", "--cluster", "--host", "--hostname", "-f", "--file", "--filename", "--output", "-o", "--local-config",
})


def _positionals(args: list[str], *, skip_values: bool = True) -> list[str]:
    """The words that are not flags; with ``skip_values``, also skipping the value of a known value-taking flag.

    The same short flag may take a value in one CLI (``vercel -t X``) and be boolean in another (``pnpm -r publish``),
    so ``_classify`` reads the command both ways and keeps every detection.
    """
    words: list[str] = []
    skip = False
    for arg in args:
        if skip:
            skip = False
            continue
        if arg.startswith("-"):
            skip = skip_values and "=" not in arg and arg.lower() in _VALUE_FLAGS
            continue
        words.append(arg)
    return words


def _flag_value(args: list[str], *names: str) -> list[str]:
    values: list[str] = []
    for index, arg in enumerate(args):
        for name in names:
            if arg == name and index + 1 < len(args):
                values.append(args[index + 1])
            elif name.startswith("--") and arg.startswith(name + "="):
                values.append(arg[len(name) + 1:])
            elif not name.startswith("--") and len(name) == 2 and arg.startswith(name) and len(arg) > 2 and not arg.startswith("--"):
                values.append(arg[2:])
    return values


def sql_is_read_only(sql: str) -> bool:
    """True when every statement only reads (SELECT/WITH/EXPLAIN/SHOW...). Unknown text counts as a write."""
    text = re.sub(r"--[^\n]*", " ", sql)
    text = re.sub(r"/\*.*?\*/", " ", text, flags=re.DOTALL)
    text = re.sub(r"\$\$.*?\$\$", " $$ ", text, flags=re.DOTALL)
    text = re.sub(r"'(?:[^']|'')*'", "''", text)
    statements = [part.strip() for part in text.split(";") if part.strip()]
    if not statements:
        return False
    for statement in statements:
        first = statement.split(None, 1)[0].lower().strip("(")
        if first not in _READ_ONLY_SQL_START:
            return False
        if first in {"select", "with", "values", "table"} and _SQL_WRITE_WORDS.search(statement):
            return False
    return True


def _read_body(value: str, cwd: Path | None) -> str | None:
    """The request body or SQL a flag points at; ``@file`` is read from ``cwd``. None when it cannot be read."""
    if not value.startswith("@"):
        return value
    if cwd is None:
        return None
    try:
        path = Path(value[1:])
        path = path if path.is_absolute() else cwd / path
        return path.read_text(encoding="utf-8", errors="replace")[:200_000]
    except OSError:
        return None


def _sql_from_body(body: str) -> str:
    match = re.search(r'"query"\s*:\s*"((?:[^"\\]|\\.)*)"', body)
    if match:
        return bytes(match.group(1), "utf-8").decode("unicode_escape", errors="replace")
    return body


def _http_actions(args: list[str], segment: str, cwd: Path | None) -> list[tuple[str, str]]:
    text = " ".join(args)
    found: list[tuple[str, str]] = []
    method = next(iter(_flag_value(args, "-X", "--request", "-Method")), "").upper()
    bodies = _flag_value(args, "-d", "--data", "--data-raw", "--data-binary", "--data-urlencode", "--json", "-Body", "--body-data", "--post-data")
    if not method:
        method = "POST" if bodies else "GET"
    if re.search(r"api\.supabase\.com/v1/projects/[^/\s]+/database/(query|migrations)", text):
        sqls = [_read_body(body, cwd) for body in bodies]
        if not sqls or any(sql is None or not sql_is_read_only(_sql_from_body(sql)) for sql in sqls):
            found.append(("db_write", "SQL via Supabase Management API"))
    if re.search(r"api\.supabase\.com/v1/projects/[^/\s]+/(api-keys|secrets)", text):
        found.append(("credentials" if method == "GET" else "deploy", "chaves/segredos via Supabase Management API"))
    if re.search(r"\.supabase\.co/rest/v1/", text) and method in {"POST", "PUT", "PATCH", "DELETE"}:
        found.append(("db_write", f"{method} na REST API do Supabase"))
    return found


def _host_is_local(args: list[str]) -> bool:
    hosts = _flag_value(args, "-h", "--host", "-S", "--server")
    for arg in args:
        match = re.search(r"\b(?:postgres(?:ql)?|mysql|mongodb(?:\+srv)?)://(?:[^@/\s]*@)?([^:/?\s]+)", arg)
        if match:
            hosts.append(match.group(1))
        match = re.search(r"\bhost=([^\s]+)", arg)
        if match:
            hosts.append(match.group(1))
    return all(_LOCAL_HOSTS.match(host.strip("[]") if host != "[::1]" else host) for host in hosts)


def _sql_client_actions(program: str, args: list[str], cwd: Path | None) -> list[tuple[str, str]]:
    if _host_is_local(args):
        return []
    commands = _flag_value(args, "-c", "--command", "-e", "--execute", "-Q", "--eval")
    files = _flag_value(args, "-f", "--file", "-i", "--input-file")
    sqls: list[str | None] = [*commands, *(_read_body("@" + name, cwd) for name in files)]
    if not sqls or any(sql is None or not sql_is_read_only(sql) for sql in sqls):
        return [("db_write", f"{program} em host remoto")]
    return []


def _classify(words: list[str], segment: str, cwd: Path | None) -> list[tuple[str, str]]:
    """Every action of this simple command, reading it with and without skipping flag values (union of both).

    Skipping catches ``fly --access-token X deploy``; not skipping catches ``pnpm -r publish`` (boolean ``-r``). The union
    detects at least what the original word-by-word reading did. Labels stay clean either way (``safe_detail``).
    """
    found = _classify_once(words, segment, cwd, skip_values=True)
    kinds = {kind for kind, _detail in found}
    for kind, detail in _classify_once(words, segment, cwd, skip_values=False):
        if kind not in kinds:  # the second reading only adds what the first missed (one label per kind)
            kinds.add(kind)
            found.append((kind, detail))
    return found


def _classify_once(words: list[str], segment: str, cwd: Path | None, *, skip_values: bool) -> list[tuple[str, str]]:
    words = _unwrap(words)
    if not words:
        return []
    program = _program(words[0])
    args = words[1:]
    pos = [p.lower() for p in _positionals(args, skip_values=skip_values)]
    first = pos[0] if pos else ""
    second = pos[1] if len(pos) > 1 else ""
    flags = {arg.lower().split("=", 1)[0] for arg in args if arg.startswith("-")}
    linked = bool(flags & {"--linked", "--db-url"})
    found: list[tuple[str, str]] = []

    if program == "supabase":
        pair = (first, second)
        if pair in {("functions", "deploy"), ("functions", "delete")}:
            found.append(("deploy", f"supabase functions {second}"))
        elif pair == ("db", "push") or (pair in {("db", "reset"), ("migration", "up"), ("migration", "repair")} and linked):
            found.append(("db_write", f"supabase {first} {second}"))
        elif pair in {("secrets", "set"), ("secrets", "unset")}:
            found.append(("deploy", f"supabase secrets {second}"))
        elif pair == ("projects", "api-keys"):
            found.append(("credentials", "supabase projects api-keys"))
    elif program in {"vercel", "vc"}:
        if "--prod" in flags or first in {"deploy", "promote", "rollback", "redeploy", "remove", "rm"} or (
            first in {"env"} and second in {"add", "rm", "remove"}
        ) or (not first and not flags & {"--version", "-v", "--help", "-h"}) or first.startswith((".", "/")):
            found.append(("deploy", f"vercel {first or ''}".strip()))
    elif program in {"netlify", "ntl"}:
        if first in {"deploy", "env:set", "env:unset", "sites:delete"}:
            found.append(("deploy", f"netlify {first}"))
    elif program == "firebase":
        if any(p == "deploy" or p.endswith(":deploy") for p in pos):
            found.append(("deploy", "firebase deploy"))
        elif first in {"firestore:delete", "database:set", "database:update", "database:push", "database:remove", "functions:delete"}:
            found.append(("db_write" if first.startswith(("firestore", "database")) else "deploy", f"firebase {first}"))
    elif program in {"fly", "flyctl"}:
        if first in {"deploy", "scale"} or (first == "secrets" and second in {"set", "unset"}) or (first in {"apps", "machine", "machines"} and second in {"destroy", "remove"}):
            found.append(("deploy", f"fly {first}"))
    elif program == "wrangler":
        if first in {"deploy", "publish"} or (first == "pages" and second in {"deploy", "publish"}) or (first == "versions" and second == "deploy") or (first == "secret" and second in {"put", "delete"}):
            found.append(("deploy", f"wrangler {first}"))
        elif first == "d1" and second in {"execute", "migrations"} and "--remote" in flags:
            sqls = _flag_value(args, "--command")
            if second == "migrations" or not sqls or not all(sql_is_read_only(sql) for sql in sqls):
                found.append(("db_write", f"wrangler d1 {second} --remote"))
    elif program == "railway":
        if first in {"up", "redeploy", "down"} or (first in {"variables", "variable"} and "--set" in flags):
            found.append(("deploy", f"railway {first}"))
    elif program == "heroku":
        if first in {"releases:rollback", "config:set", "config:unset", "ps:scale", "pg:reset", "apps:destroy", "container:release", "container:push"}:
            found.append(("deploy", f"heroku {first}"))
    elif program == "gcloud":
        if "deploy" in pos or (first == "builds" and second == "submit"):
            found.append(("deploy", "gcloud " + " ".join(pos[:3])))
        elif "delete" in pos[:4]:
            found.append(("infra", "gcloud " + " ".join(pos[:3])))
        elif pos[:3] == ["secrets", "versions", "access"]:
            found.append(("credentials", "gcloud secrets versions access"))
    elif program == "az":
        if "deploy" in pos or "up" in pos[:2] or (first == "deployment" and "create" in pos):
            found.append(("deploy", "az " + " ".join(pos[:3])))
        elif pos[:3] == ["keyvault", "secret", "show"]:
            found.append(("credentials", "az keyvault secret show"))
    elif program == "aws":
        service, operation = first, second
        writes = {
            "cloudformation": {"deploy", "create-stack", "update-stack", "delete-stack"},
            "lambda": {"update-function-code", "update-function-configuration", "publish-version", "delete-function"},
            "ecs": {"update-service", "delete-service"},
            "amplify": {"start-job", "start-deployment"},
            "elasticbeanstalk": {"update-environment", "terminate-environment"},
            "cloudfront": {"create-invalidation"},
        }
        if operation in writes.get(service, set()):
            found.append(("deploy", f"aws {service} {operation}"))
        elif service == "s3" and operation in {"sync", "cp", "mv"} and pos[-1:] and pos[-1].startswith("s3://"):
            found.append(("deploy", f"aws s3 {operation} para bucket"))
        elif service == "s3" and operation in {"rm", "rb"}:
            found.append(("deploy", f"aws s3 {operation}"))
        elif (service, operation) in {("secretsmanager", "get-secret-value")} or (service == "ssm" and operation.startswith("get-parameter") and "--with-decryption" in flags):
            found.append(("credentials", f"aws {service} {operation}"))
    elif program in {"terraform", "tofu", "terragrunt"}:
        if first in {"apply", "destroy", "import", "run-all"} or (first == "state" and second in {"rm", "mv", "push"}):
            if first != "run-all" or second in {"apply", "destroy"}:
                found.append(("infra", f"{program} {first}"))
    elif program == "pulumi":
        if first in {"up", "update", "destroy", "import"} or (first == "stack" and second == "rm"):
            found.append(("infra", f"pulumi {first}"))
    elif program in {"cdk", "serverless", "sls", "sam", "eb", "copilot", "kamal", "sst", "amplify"}:
        if any(p in {"deploy", "destroy", "remove", "delete", "terminate", "redeploy", "rollback", "publish", "push"} for p in pos[:2]):
            found.append(("deploy", f"{program} {' '.join(pos[:2])}"))
    elif program == "cap" and "deploy" in pos:
        found.append(("deploy", "capistrano deploy"))
    elif program in {"eas", "expo"}:
        if first in {"submit", "update", "publish"}:
            found.append(("deploy", f"{program} {first}"))
    elif program in {"kubectl", "oc"}:
        if "--dry-run" not in flags and (
            first in {"apply", "create", "delete", "replace", "patch", "scale", "set", "edit"} or (first == "rollout" and second in {"restart", "undo"})
        ):
            found.append(("infra", f"{program} {first}"))
    elif program == "helm":
        if first in {"install", "upgrade", "uninstall", "delete", "rollback"} and "--dry-run" not in flags:
            found.append(("infra", f"helm {first}"))
    elif program in {"docker", "podman"}:
        if first == "push" or (first == "buildx" and "--push" in flags) or (first == "stack" and second == "deploy") or (first == "compose" and "push" in pos):
            found.append(("publish", f"{program} {first}"))
    elif program in {"npm", "pnpm", "yarn", "bun"}:
        if first in {"publish", "unpublish", "deprecate"} or (program == "yarn" and first == "npm" and second == "publish"):
            found.append(("publish", f"{program} {first}"))
        else:
            script = second if first in {"run", "run-script"} else first
            builtin = {"install", "i", "add", "remove", "test", "build", "dev", "start", "lint", "exec", "x", "ci", "audit", "outdated", "ls", "list", "why", "init", "create", "link", "update", "upgrade"}
            if script and script not in builtin and (_SENSITIVE_NAME.search(script) or _PROD_NAME.search(script)):
                found.append(("deploy", f"script {script}"))
    elif program in {"cargo"}:
        if first in {"publish", "yank", "owner"}:
            found.append(("publish", f"cargo {first}"))
    elif program == "twine" and first == "upload":
        found.append(("publish", "twine upload"))
    elif program in {"uv", "poetry", "flit", "hatch", "vsce", "ovsx"} and first == "publish":
        found.append(("publish", f"{program} publish"))
    elif program == "gem" and first in {"push", "yank"}:
        found.append(("publish", f"gem {first}"))
    elif program == "dotnet" and first == "nuget" and second == "push":
        found.append(("publish", "dotnet nuget push"))
    elif program in {"mvn", "mvnw"} and any(p in {"deploy", "release:perform"} for p in pos):
        found.append(("publish", "mvn deploy"))
    elif program in {"gradle", "gradlew"} and any(p.startswith("publish") and "local" not in p for p in pos):
        found.append(("publish", "gradle publish"))
    elif program == "gh":
        if first == "release" and second in {"create", "delete", "upload", "edit"}:
            found.append(("release", f"gh release {second}"))
        elif first == "workflow" and second == "run":
            found.append(("release", "gh workflow run"))
        elif first == "secret" and second in {"set", "delete"}:
            found.append(("deploy", f"gh secret {second}"))
    elif program in _TASK_RUNNERS:
        target = next((p for p in pos if _SENSITIVE_NAME.search(p) or _PROD_NAME.search(p)), None)
        if target:
            found.append(("deploy", f"{program} {target}"))
    elif program in _SQL_CLIENTS:
        found.extend(_sql_client_actions(program, args, cwd))
    elif program == "turso" and first == "db" and second == "shell":
        statements = pos[3:]
        if not statements or not all(sql_is_read_only(sql) for sql in statements):
            found.append(("db_write", "turso db shell"))
    elif program in _HTTP_CLIENTS:
        found.extend(_http_actions(args, segment, cwd))
    if not found:
        script_word = None
        if program in _SCRIPT_RUNNERS and pos:
            script_word = next((p for p in _positionals(args, skip_values=skip_values) if re.search(r"\.(sh|ps1|js|mjs|cjs|ts|py|rb|php)$", p, re.IGNORECASE)), None)
        elif re.search(r"[\\/]", words[0]) or re.search(r"\.(sh|ps1)$", words[0], re.IGNORECASE):
            script_word = words[0]
        if script_word:
            stem = re.split(r"[\\/]", script_word)[-1].rsplit(".", 1)[0]
            if _SENSITIVE_NAME.search(stem):
                found.append(("deploy", f"script {re.split(r'[\\/]', script_word)[-1]}"))
    return found


_HEREDOC = re.compile(r"<<-?[ \t]*(['\"]?)([A-Za-z_][A-Za-z0-9_]*)\1[^\n]*\n")


def strip_heredocs(command: str) -> str:
    """``command`` without here-document bodies: they are stdin data, not commands the shell runs."""
    out: list[str] = []
    position = 0
    while True:
        match = _HEREDOC.search(command, position)
        if match is None:
            out.append(command[position:])
            return "".join(out)
        out.append(command[position:match.end()])
        terminator = re.compile(rf"^[ \t]*{re.escape(match.group(2))}[ \t]*$", re.MULTILINE)
        end = terminator.search(command, match.end())
        if end is None:
            return "".join(out)
        position = end.end()


def _inner_commands(words: list[str]) -> list[str]:
    """The command string a nested shell or ``eval`` runs, if this simple command is one."""
    words = _unwrap(words)
    if not words:
        return []
    program = _program(words[0])
    if program not in _NESTED:
        return []
    if program in {"eval", "invoke-expression", "iex"}:
        return [" ".join(words[1:])] if len(words) > 1 else []
    for index, word in enumerate(words[1:], start=1):
        if word.lower() in _NESTED_FLAGS and index + 1 < len(words):
            return [" ".join(words[index + 1:])]
    return []


def _substitutions(command: str) -> list[str]:
    inner = re.findall(r"\$\(((?:[^()]|\([^()]*\))*)\)", command)
    inner += re.findall(r"`([^`]*)`", command)
    return [text for text in inner if text.strip()]


def production_actions(command: str, tool: str, *, cwd: Path | None = None, _depth: int = 0) -> list[ProductionAction]:
    """Every production-impacting action in ``command``, each with the simple command that performs it."""
    if not isinstance(command, str) or not command.strip():
        return []
    dialect = "powershell" if tool == "powershell" else default_shell()
    word_dialect = "posix" if dialect == "posix" else "other"
    command = strip_heredocs(command)
    analysis = analyze_for(command, dialect)
    actions: list[ProductionAction] = []
    seen: set[tuple[str, str]] = set()

    def add(kind: str, detail: str, segment: str) -> None:
        if (kind, detail) not in seen:
            seen.add((kind, detail))
            actions.append(ProductionAction(kind, detail, segment[:300]))

    nested: list[str] = []
    for segment in analysis.subcommands:
        words = _words(segment, word_dialect)
        for kind, detail in _classify(words, segment, cwd):
            add(kind, detail, segment)
        nested.extend(_inner_commands(words))
    nested.extend(_substitutions(command))
    if _depth < _MAX_DEPTH:
        for inner in nested:
            for action in production_actions(inner, tool, cwd=cwd, _depth=_depth + 1):
                add(action.kind, action.detail, action.segment)
    if not analysis.subcommands:
        # Too long or unreadable for the analysis: fall back to multi-word patterns (fail closed).
        plain = re.sub(r"[\"'`\\]", " ", command)
        for pattern, kind, detail in _FALLBACK_PATTERNS:
            match = pattern.search(plain)
            if match:
                add(kind, detail, match.group(0))
    return actions


# The words that power the host off or restart it. ``init 0``/``init 6``, ``telinit`` and the Windows DLL entry points
# are listed too. Matching is on the word, like the original hard block: the exemptions below are the exception.
POWER_WORD = re.compile(
    r"\b(?:shutdown|reboot|halt|poweroff)\b"
    r"|\bSetSuspendState\b|\bExitWindowsEx\b|\bInitiateSystemShutdown(?:Ex)?\b|\bWin32Shutdown(?:Tracker)?\b"
    r"|sysrq-trigger\b",
    re.IGNORECASE,
)
# ``init 0``/``init 6``/``telinit``: ``init`` is also a subcommand of many CLIs (``uv init s``, ``git init 5``), so an
# ``init`` right after one of these programs is that CLI's subcommand. Any other place (start of a segment, behind sudo,
# a path such as /sbin/init, an unknown program) still counts: the list only removes known false positives.
_INIT_WORD = re.compile(r"\b(tel)?init(?:\.exe)?\s+[06sS]\b", re.IGNORECASE)
_INIT_SUBCOMMAND_CLIS = frozenset({
    "uv", "git", "npm", "pnpm", "yarn", "bun", "deno", "cargo", "poetry", "pdm", "hatch", "rye", "go", "dotnet",
    "terraform", "tofu", "terragrunt", "pulumi", "helm", "docker", "gh", "eb", "conda", "mamba", "pip", "pipenv",
    "mvn", "gradle", "ng", "nx", "npx", "pnpx", "bunx", "vue", "rails", "flutter", "firebase", "supabase", "vercel",
    "wrangler", "netlify", "amplify", "cdk", "sam", "copilot", "kamal", "sst", "jj", "hg", "svn", "dvc", "tsc", "eslint",
    "composer", "bundle", "mix", "stack", "cabal", "zig", "swift", "west", "repo", "lerna", "turbo", "pre-commit",
})
_KILL_COMMAND = re.compile(r"\bkill((?:[ \t]+(?:\$\(\([^()]*\)\)|[^\s;&|)])+)+)", re.IGNORECASE)
_KILL_ARG = re.compile(r"\$\(\([^()]*\)\)|\S+")
_ENCODED_COMMAND = re.compile(r"(?i)\b(?:powershell|pwsh)(?:\.exe)?\b[^\n]*?\s-(?:e|ec|enc|encodedcommand)\s+([A-Za-z0-9+/=]{8,})")


def _init_hits(text: str) -> int:
    hits = 0
    for match in _INIT_WORD.finditer(text):
        prefix = text[:match.start()]
        if not match.group(1) and prefix and not prefix[-1].isspace() and prefix[-1] not in ";&|(":
            hits += 1  # part of a path (/sbin/init 0)
            continue
        previous = prefix.split()[-1] if not match.group(1) and prefix.split() else ""
        if previous and _program(previous) in _INIT_SUBCOMMAND_CLIS:
            continue
        hits += 1
    return hits


def _kill_hits(text: str) -> int:
    """``kill`` aimed at PID 1 or -1 (init / every process). ``kill -1 1234`` is SIGHUP to 1234, not a hit."""
    hits = 0
    for match in _KILL_COMMAND.finditer(text):
        args = _KILL_ARG.findall(match.group(1))
        index = 0
        if args and args[0] == "--":
            index = 1
        elif args and args[0].lower() in {"-s", "-n", "--signal"}:
            if len(args) > 1 and _is_signal_zero(args[1]):
                continue  # signal 0 only tests whether the process exists
            index = 2
        elif args and args[0].lower() in {"-l", "-L", "--list", "--table"}:
            continue
        elif args and args[0].startswith("-") and len(args[0]) > 1:
            if _is_signal_zero(args[0][1:]):
                continue  # kill -0 only tests whether the process exists
            index = 1  # the signal (-9, -KILL, -1 = SIGHUP)
        rest = args[index:]
        if rest[:1] == ["--"]:
            rest = rest[1:]
        if any(_kill_target_is_init(arg) for arg in rest):
            hits += 1
    return hits


_KILL_ARITHMETIC = re.compile(r"^\$(?:\(\(\s*(-?\s*[0-9]+)\s*\)\)|\[\s*(-?\s*[0-9]+)\s*\])$")


def _is_signal_zero(signal: str) -> bool:
    """Signal 0 (``-0``, ``-s 0``, ``-SIG0``) sends nothing: it only tests whether the process exists."""
    name = signal.strip("'\"").upper()
    if name.startswith("SIG"):
        name = name[3:]
    return name.isdigit() and int(name) == 0


def _kill_target_is_init(arg: str) -> bool:
    """PID 1 or -1 however it is written (``01``, ``0x1``, ``'1'``, ``$((1))``, ``$[01]``). An arithmetic expansion
    counts only when it holds digits alone; one with a variable (``$((PID+1))``, ``$(($$))``) is not read as PID 1,
    like a plain variable (``$PID``) or a job (``%1``)."""
    clean = arg.strip("'\"")
    arithmetic = _KILL_ARITHMETIC.match(clean)
    if arithmetic:
        clean = (arithmetic.group(1) or arithmetic.group(2)).replace(" ", "")
    elif clean.startswith("$"):
        return False
    sign = -1 if clean.startswith("-") else 1
    digits = clean[1:] if sign < 0 else clean
    try:
        value = int(digits, 16) if digits.lower().startswith("0x") else int(digits, 10)
    except ValueError:
        return False
    return sign * value in {1, -1}


# A power word glued to a short flag (``git grep -Oreboot``) has no word boundary in front of it.
_GLUED_POWER = re.compile(r"(?<![\w-])-[A-Za-z]{1,4}?(?:shutdown|reboot|halt|poweroff)\b", re.IGNORECASE)


def _count_power(text: str) -> int:
    return len(POWER_WORD.findall(text)) + len(_GLUED_POWER.findall(text)) + _init_hits(text) + _kill_hits(text)


def _power_hits(text: str) -> int:
    """How many power words ``text`` holds, also when quotes or escapes split one (sh"ut"down, sh\\utdown, shut^down)."""
    no_quotes = re.sub(r"[\"'^`]", "", text)
    return max(
        _count_power(re.sub(r"[\"'^`\\]", " ", text)),
        _count_power(no_quotes.replace("\\", "/")),
        _count_power(no_quotes.replace("\\", "")),
    )


def encoded_command_payloads(command: str) -> list[str] | None:
    """The decoded text of every ``powershell -EncodedCommand`` payload; None when one cannot be decoded."""
    import base64
    import binascii

    texts: list[str] = []
    for payload in _ENCODED_COMMAND.findall(command):
        try:
            texts.append(base64.b64decode(payload + "=" * (-len(payload) % 4)).decode("utf-16-le", errors="ignore"))
        except (ValueError, binascii.Error):
            return None
    return texts


def _decoded_power(command: str) -> bool:
    """True when a ``powershell -EncodedCommand`` payload holds a power word (fail closed when it cannot be read)."""
    texts = encoded_command_payloads(command)
    if texts is None:
        return True
    return any(_power_hits(text) for text in texts)
# Programs whose arguments are only printed, searched or looked up: a power word there is data.
_DATA_PROGRAMS = frozenset({
    "echo", "printf", "grep", "egrep", "fgrep", "rg", "cat", "man", "which", "ls", "dir",
    "write-output", "write-host", "select-string", "findstr", "get-help", "help", "get-content",
})
# Options that make one of those programs run another program (``rg --pre``, ``man -P``) or set a variable (``printf -v``).
_DATA_PROGRAM_EXEC_FLAGS = {
    "rg": ("--pre", "--hostname-bin"), "man": ("-p", "--pager", "-h", "--html"), "printf": ("-v",),
}
# ``git grep`` is not here: ``-O<cmd>``/``--open-files-in-pager`` runs a program.
_GIT_READ_ONLY = frozenset({"log", "show", "diff", "status", "blame", "shortlog"})
# Redirections that only discard output or duplicate a descriptor; any other ``>`` writes a file (``echo reboot >>
# ~/.bashrc``), which may run later, so a power word in such a command is never data.
_HARMLESS_REDIRECT = re.compile(r"(?:\d*|&)>>?\|?[ \t]*(?:/dev/null|nul|\$null)(?=\s|$|[;&|)])|\d*>&\d+", re.IGNORECASE)
# awk (``print > "f"``, ``system()``) and sed (``-i``, ``w f``) write files or run commands from the text they read, so
# they count as writers too (rodada 3 do red team): ``echo reboot | awk '{print > "/etc/cron.d/x"}'`` is never data.
_FILE_WRITERS = frozenset({
    "tee", "tee-object", "out-file", "set-content", "add-content", "dd", "sponge", "install", "cp", "mv",
    "awk", "gawk", "mawk", "nawk", "busybox", "sed", "gsed", "perl",
})
_SYSTEMCTL_READ_ONLY = frozenset({"status", "show", "cat", "is-active", "is-enabled", "is-failed", "list-units", "list-dependencies", "help"})
# Programs that run text that may come from elsewhere (stdin, a file, a variable): with any power word in the command,
# nothing is exempt.
_TEXT_EXECUTORS = frozenset({
    "sh", "bash", "zsh", "dash", "ksh", "fish", "ash", "busybox", "cmd", "powershell", "pwsh", "source", ".", "eval",
    "iex", "invoke-expression", "invoke-command", "xargs", "python", "python3", "py", "node", "perl", "ruby", "php",
    "deno", "bun", "tsx", "lua", "osascript", "cscript", "wscript", "mshta", "at", "batch", "crontab", "schtasks",
    "start", "start-process", "saps", "call", "exec", "su", "sudo", "doas", "pkexec", "runas", "env", "nohup",
    "setsid", "timeout", "watch", "nice", "ionice", "stdbuf", "time", "command", "builtin", "find", "wmic", "rundll32",
    # They run text on another host or in a container (``echo reboot | ssh h sh``): the base blocked them, so do we.
    "ssh", "docker", "podman", "kubectl", "wsl",
})
_NESTED_EXACT_FLAGS = frozenset({"-c", "/c", "-command"})
_EXECUTING_SYNTAX = re.compile(r"\$\(|\$\{|`|<\(|>\(|@\(")


def _strip_git_message(args: list[str]) -> list[str] | None:
    """``git commit`` arguments without the ``-m``/``--message`` values; None when the form is not recognised."""
    kept: list[str] = []
    index = 0
    while index < len(args):
        arg = args[index]
        if arg in {"-m", "--message"}:
            index += 2
            continue
        if arg.startswith("--message="):
            index += 1
            continue
        if re.match(r"^-[A-Za-z]+$", arg) and "m" in arg[1:]:
            # A cluster such as -am: the message is the next word when m is last, otherwise the rest of the cluster.
            index += 2 if arg.endswith("m") else 1
            continue
        kept.append(arg)
        index += 1
    return kept


def _power_word_is_data(segment: str, words: list[str], depth: int, dialect: str = "posix") -> bool:
    """True when every power word in this simple command is an argument that is only printed, searched or recorded."""
    if not words or _EXECUTING_SYNTAX.search(segment):
        return False
    # An unquoted (...) or {...} argument runs as a command in PowerShell (Write-Output (shutdown)); elsewhere it is a
    # subshell or a syntax error, never plain data.
    try:
        raw = shlex.split(segment, posix=False)
    except ValueError:
        return False
    if any(token.startswith(("(", "{")) for token in raw):
        return False
    if dialect != "posix":
        # An operator the analysis left in the segment (cmd/PowerShell ``&``, ``|``, ``;``) may start another command.
        if any(not token.startswith(("'", '"')) and re.search(r"[&|;]", token) for token in raw):
            return False
    if re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", words[0]):
        return False
    program = _program(words[0])
    args = words[1:]
    if program in _DATA_PROGRAMS:
        if _power_hits(words[0]):
            return False
        flags = _DATA_PROGRAM_EXEC_FLAGS.get(program, ())
        return not any(arg.lower() == flag or arg.lower().startswith(flag + "=") for arg in args for flag in flags)
    if program == "git":
        if not args or args[0].startswith("-"):
            return False  # git -c / -C / --exec-path in front of the subcommand: not a recognised form
        rest = args[1:]
        if args[0] == "commit":
            kept = _strip_git_message(rest)
            return kept is not None and not any(_power_hits(arg) for arg in kept)
        if args[0] in _GIT_READ_ONLY:
            return not any(arg.startswith(("--ext-diff", "--textconv", "--output")) for arg in rest)
        return False
    if program in {"systemctl", "loginctl"}:
        verbs = [arg.lower() for arg in args if not arg.startswith("-")]
        return bool(verbs) and verbs[0] in _SYSTEMCTL_READ_ONLY
    if program in {"bash", "sh", "zsh", "dash", "ksh", "cmd", "powershell", "pwsh"}:
        # Exactly ``shell -c "<command>"``: the inner command is judged on its own (git commit -m "reboot" inside passes).
        if dialect != "posix":
            # Outside POSIX the words lose their quotes greedily; take the raw words and drop one pair of outer quotes.
            try:
                raw = shlex.split(segment, posix=False)
            except ValueError:
                return False
            args = [token[1:-1] if len(token) > 1 and token[0] == token[-1] and token[0] in "'\"" else token for token in raw[1:]]
        for index, arg in enumerate(args):
            if arg.lower() in _NESTED_EXACT_FLAGS and index + 1 < len(args):
                if any(_power_hits(other) for other in args[:index] + args[index + 2:]):
                    return False
                return not host_power_command(args[index + 1], _depth=depth + 1)
        return False
    return False


def _all_power_words_are_data(command: str, depth: int) -> bool:
    if depth > _MAX_DEPTH:
        return False
    dialect = default_shell()
    word_dialect = "posix" if dialect == "posix" else "other"
    body = strip_heredocs(command)
    analysis = analyze_for(body, dialect)
    if not analysis.subcommands:
        return False
    if _EXECUTING_SYNTAX.search(body) and _power_hits(body):
        return False
    unquoted = re.sub(r"'[^']*'|\"[^\"]*\"", "", body)
    if ">" in _HARMLESS_REDIRECT.sub("", unquoted):
        return False  # writes a file (or a here-document into one): the text may run later
    # A pipe or an input redirection feeds text to a later command: a program there that runs text (``echo reboot |
    # python -c '...os.system(sys.stdin.read())'``) would run the word, so no executor is exempt (rodada 3, R3-B2).
    feeds_stdin = bool(re.search(r"\||<", unquoted))
    if dialect != "posix" and re.search(r"[&|;]", re.sub(r"'[^']*'|\"[^\"]*\"", "", body)):
        # The cmd/PowerShell analysis may drop an operator from a segment (``echo hi & <cmd>`` reads as one echo).
        return False
    found_in_segments = 0
    for segment in analysis.subcommands:
        words = _words(segment, word_dialect)
        hits = _power_hits(segment)
        if words and _program(words[0]) in _FILE_WRITERS:
            return False  # echo reboot | tee -a ~/.bashrc
        if not hits:
            if words and _program(words[0]) in _TEXT_EXECUTORS and (feeds_stdin or not _is_plain_nested_shell(words)):
                return False
            continue
        found_in_segments += hits
        if not _power_word_is_data(segment, words, depth, dialect):
            return False
    # Every occurrence must sit in a simple command the analysis returned; one it skipped is never exempt.
    return found_in_segments >= _power_hits(body)


def _is_plain_nested_shell(words: list[str]) -> bool:
    """``bash -c "<text>"`` with nothing else: it runs only that text, which holds no power word here.

    ``-`` as the script (``pwsh -Command -``) runs standard input, so it is never plain."""
    program = _program(words[0])
    if program not in {"bash", "sh", "zsh", "dash", "ksh", "cmd", "powershell", "pwsh", "python", "python3", "py", "node"}:
        return False
    return len(words) >= 3 and words[1].lower() in _NESTED_EXACT_FLAGS | {"-e"} and words[2].strip() != "-"


def host_power_command(command: str, *, _depth: int = 0) -> bool:
    """True when ``command`` may power the host off or restart it.

    Blocks on the word (``shutdown``, ``reboot``, ``halt``, ``poweroff``, ``init 0/6``, ``telinit``, ``SetSuspendState``),
    as the original hard block did, and exempts only when every occurrence is clearly data: the message of ``git
    commit -m``, an argument of ``echo``/``printf``/``grep``/``rg``/``cat``/``man``/``which``/``ls``, a read-only ``git`` or
    ``systemctl`` query, a here-document body fed to a program that does not run it, or the same inside exactly ``bash -c
    "..."``. Any program that runs text from elsewhere (a shell reading stdin, ``xargs``, ``find -exec``, an interpreter),
    a substitution, a wrapper (``sudo -u``, ``timeout``) or a command the analysis cannot read keeps the block.
    """
    if not isinstance(command, str):
        return False
    try:
        if _decoded_power(command) or "sysrq-trigger" in command.lower():
            return True
        if not _power_hits(command):
            return False
        return not _all_power_words_are_data(command, _depth)
    except Exception:  # noqa: BLE001 - an analysis that cannot run must not open a host-damaging command
        return True


__all__ = ["KIND_LABELS", "ProductionAction", "host_power_command", "production_actions", "sql_is_read_only", "strip_heredocs"]
