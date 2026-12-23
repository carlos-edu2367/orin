"""Every built-in tool spec, in the order the model has always seen them (W4)."""
from __future__ import annotations

from functools import lru_cache

from agentos.agentic.tools.files.read import SPECS as _files_read
from agentos.agentic.tools.files.write import SPECS as _files_write
from agentos.agentic.tools.files.edit import SPECS as _files_edit
from agentos.agentic.tools.files.notebook import SPECS as _files_notebook
from agentos.agentic.tools.files_delivery import SPECS as _files_delivery
from agentos.agentic.tools.search.glob import SPECS as _search_glob
from agentos.agentic.tools.search.grep import SPECS as _search_grep
from agentos.agentic.tools.planning.plan_mode import SPECS as _planning_plan_mode
from agentos.agentic.tools.orin.verify import SPECS as _orin_verify
from agentos.agentic.tools.orin.resolve_findings import SPECS as _orin_resolve_findings
from agentos.agentic.tools.orin.pipelines import SPECS as _orin_pipelines
from agentos.agentic.tools.orin.goal import SPECS as _orin_goal
from agentos.agentic.tools.planning.todo import SPECS as _planning_todo
from agentos.agentic.tools.planning.tasks import SPECS as _planning_tasks
from agentos.agentic.tools.planning.task_claim import SPECS as _planning_task_claim
from agentos.agentic.tools.web.fetch import SPECS as _web_fetch
from agentos.agentic.tools.interaction.ask_user import SPECS as _interaction_ask_user
from agentos.agentic.tools.web.search import SPECS as _web_search
from agentos.agentic.tools.orin.search_code import SPECS as _orin_search_code
from agentos.agentic.tools.shell.bash import SPECS as _shell_bash
from agentos.agentic.tools.shell.powershell import SPECS as _shell_powershell
from agentos.agentic.tools.shell.tasks import SPECS as _shell_tasks
from agentos.agentic.tools.git.worktree import SPECS as _git_worktree
from agentos.agentic.tools.orin.preview import SPECS as _orin_preview
from agentos.agentic.tools.orin.memory import SPECS as _orin_memory
from agentos.agentic.tools.orin.pulse import SPECS as _orin_pulse
from agentos.agentic.tools.orin.recall_results import SPECS as _orin_recall_results
from agentos.agentic.tools.agents.agent import SPECS as _agents_agent
from agentos.agentic.tools.agents.team import SPECS as _agents_team
from agentos.agentic.tools.orin.skills_admin import SPECS as _orin_skills_admin
from agentos.agentic.tools.mcp.admin import SPECS as _mcp_admin
from agentos.agentic.tools.mcp.resources import SPECS as _mcp_resources
from agentos.agentic.tools.orin.plugins_admin import SPECS as _orin_plugins_admin
from agentos.agentic.tools.orin.projects import SPECS as _orin_projects
from agentos.agentic.tools.orin.models_catalog import SPECS as _orin_models_catalog
from agentos.agentic.tools.orin.media import SPECS as _orin_media
from agentos.agentic.tools.orin.themes import SPECS as _orin_themes
from agentos.agentic.tools.orin.orin_pc import SPECS as _orin_pc
from agentos.agentic.tools.scheduling.cron import SPECS as _scheduling_cron
from agentos.agentic.tools.scheduling.wakeup import SPECS as _scheduling_wakeup
from agentos.agentic.tools.scheduling.monitor import SPECS as _scheduling_monitor
from agentos.agentic.tools.interaction.notify import SPECS as _interaction_notify
from agentos.agentic.tools.browser_control import SPECS as _browser_control
from agentos.agentic.tools.spec import ToolRegistry


@lru_cache(maxsize=1)
def default_registry() -> ToolRegistry:
    return ToolRegistry((
        *_files_read,
        *_files_write,
        *_files_edit,
        *_files_notebook,
        *_files_delivery,
        *_search_glob,
        *_search_grep,
        *_planning_plan_mode,
        *_orin_verify,
        *_orin_resolve_findings,
        *_orin_pipelines,
        *_orin_goal,
        *_planning_todo,
        *_planning_tasks,
        *_planning_task_claim,
        *_web_fetch,
        *_interaction_ask_user,
        *_web_search,
        *_orin_search_code,
        *_shell_bash,
        *_shell_powershell,
        *_shell_tasks,
        *_git_worktree,
        *_orin_preview,
        *_orin_memory,
        *_orin_pulse,
        *_orin_recall_results,
        *_agents_agent,
        *_agents_team,
        *_orin_skills_admin,
        *_mcp_admin,
        *_mcp_resources,
        *_orin_plugins_admin,
        *_orin_projects,
        *_orin_models_catalog,
        *_orin_media,
        *_orin_themes,
        *_orin_pc,
        *_scheduling_cron,
        *_scheduling_wakeup,
        *_scheduling_monitor,
        *_interaction_notify,
        *_browser_control,
    ))
