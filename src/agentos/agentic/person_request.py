"""Does the agent's last message need the person before the work can go on?

When it does, the turn must stop there: the question stays as the last thing on the screen, background subagents and
jobs finish what they started, and their reports wait for the person's answer. When it does not, the turn keeps
waiting for the background work as usual.

Deterministic on purpose (no model call). It favours precision: an optional offer ("se quiser ajustar algo, me fala")
is not a request, because stopping there would leave finished work idle.
"""
from __future__ import annotations

import re
import unicodedata

_MAX_CHARS = 6_000
_CODE_FENCE_RE = re.compile(r"```.*?(?:```|\Z)", re.DOTALL)
_INLINE_CODE_RE = re.compile(r"`[^`\n]*`")
_URL_RE = re.compile(r"\(?https?://[^\s)]+\)?|\((?:workspace|file)://[^)]*\)")
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?:;])\s+|\n+")
_DECORATION_RE = re.compile(r"[*_#>\"“”'()\[\]]+")

# A question only counts when it talks to the person (or closes the message).
_ADDRESSED_RE = re.compile(
    r"\b(?:voce|vc|ce|tu|teu|tua|sua|seu|suas|seus|te|contigo|posso|podemos|pode|quer|queres|prefere|preferes|concorda|"
    r"consegue|confirma|libera|aprova|fechado|fechamos|topa|bora|curtiu|mando|faco|sigo|subo|aplico|comeco|"
    r"you|your|should i|may i|can i|shall i|do i)\b"
)
_REQUEST_RE = re.compile(
    r"\b(?:"
    r"me (?:fala|falar|fale|diz|diga|dizer|manda|mande|confirma|confirme|passa|passe|responde|responda|conta|conte|da|de) "
    r"|me responde\b|me confirma\b"
    r"|(?:manda|mande|responde|responda)(?: so)? (?:um|com|o ok|ok|pode)\b"
    r"|me avis(?:a|e|ar)(?: (?:aqui|ai|no chat))? (?:assim|quando|que|se)\b"
    r"|me avis(?:a|e|ar) (?:aqui|no chat)\b"
    r"|preciso (?:da sua|do seu|que voce|que tu|de voce|de uma decisao|so do seu|so da sua)\b"
    r"|(?:so )?falta(?:ndo)? (?:so )?(?:a sua|o seu|voce)\b"
    r"|(?:so )?falta(?:m)? (?:voce )?(?:decidir|escolher|confirmar|aprovar|responder)\b"
    r"|(?:aguardo|aguardando|esperando) (?:a sua|o seu|sua|seu|voce)\b"
    r"|fico (?:no aguardo|esperando)\b|depende de voce\b"
    r"|(?:com o seu|der o|da o|me da o|so dar o|dando o) (?:ok|sinal verde)\b"
    r"|assim que voce (?:aprovar|confirmar|responder|escolher|decidir|revisar|validar|logar|fizer(?: o)? login|conectar|entrar|terminar|concluir)\b"
    r"|assim que (?:logar|fizer(?: o)? login)\b"
    r"|let me know\b|waiting for your\b|i need your\b|tell me which\b|please (?:confirm|choose|decide)\b"
    r")"
)
_OPTIONAL_RE = re.compile(
    r"\b(?:se (?:voce )?(?:quiser|precisar|achar|notar|preferir|der|surgir|aparecer|mudar)|qualquer (?:coisa|ajuste|duvida)|"
    r"quando (?:voce )?quiser|caso queira|if you (?:want|need|like|prefer)|feel free|whenever)\b"
)
_NO_NEED_RE = re.compile(
    r"\b(?:nao (?:precisa|preciso) (?:fazer nada|responder|de nada|de nenhuma decisao)|nenhuma (?:acao|decisao) sua|"
    r"no action needed|nothing needed from you)\b"
)


def _plain(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch)).lower()


def _sentences(text: str) -> list[str]:
    body = _CODE_FENCE_RE.sub(" ", str(text or "")[-_MAX_CHARS:])
    body = _URL_RE.sub(" ", _INLINE_CODE_RE.sub("x", body))
    out: list[str] = []
    for raw in _SENTENCE_SPLIT_RE.split(body):
        clean = re.sub(r"\s+", " ", _DECORATION_RE.sub("", raw)).strip(" -•·|")
        if clean:
            out.append(_plain(clean))
    return out


def asks_person(text: str) -> bool:
    """True when this final message leaves a decision, an answer or an approval with the person."""
    sentences = _sentences(text)
    if not sentences:
        return False
    if sentences[-1].endswith("?"):
        return True
    asked = False
    for sentence in sentences:
        if sentence.endswith("?"):
            asked = asked or _ADDRESSED_RE.search(sentence) is not None
        elif _REQUEST_RE.search(sentence + " ") and not _OPTIONAL_RE.search(sentence):
            asked = True
    if asked and any(_NO_NEED_RE.search(sentence) for sentence in sentences[-4:]):
        # "Não preciso de nenhuma decisão sua agora" closes the matter, unless the message still asks right after it.
        last_no_need = max(i for i, s in enumerate(sentences) if _NO_NEED_RE.search(s))
        return any(
            (s.endswith("?") and _ADDRESSED_RE.search(s))
            or (_REQUEST_RE.search(s + " ") and not _OPTIONAL_RE.search(s))
            for s in sentences[last_no_need + 1 :]
        )
    return asked


def stops_for_person(turn: object, text: str) -> bool:
    """Whether the turn ends here, on the question, instead of waiting for its background work.

    A running ``/goal`` never stops on a question of its own text: it has its own rules to block on the person.
    """
    get = getattr(turn, "get", None)
    if callable(get) and get("goal_running"):
        return False
    return asks_person(text)


__all__ = ["asks_person", "stops_for_person"]
