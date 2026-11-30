"""The tool families of the `families` list (S52-T03): family -> {action -> the flat tool it dispatches to}. No server import:
server.py builds the dispatchers from this table, `.helpers/switch_tools.py` rewrites the skills by it."""

FAMILIES: dict[str, dict[str, str]] = {
    "recipe": {"search": "search_recipes", "get": "get_recipe", "api": "find_api", "overview": "kb_overview"},
    "code_style": {"get": "get_code_style"},
    "describe": {"package": "describe_package", "schema": "describe_schema", "item": "describe_item"},
    "find": {"schema": "find_schema", "text": "find_text", "caption": "resolve_caption", "uid": "resolve_uid",
             "lookups": "list_lookups", "shell": "shell_source"},
    "uses": {"deps": "schema_deps", "sets": "who_sets", "reads": "who_reads_message"},
    "diff": {"schema": "schema_diff", "download": "review_download", "snapshot": "schema_snapshot",
             "compare": "snapshot_compare", "env": "env_diff"},
    "merge": {"plan": "merge_plan", "layers": "merge_layers", "package": "merge_package", "run": "merge_run"},
    "records": {"sample": "sample_records", "lookup": "lookup_values", "odata": "env_odata", "fixture": "make_fixture"},
    "record": {"find": "find_record", "context": "record_context", "history": "record_history",
               "transitions": "column_transitions"},
    "process": {"run": "run_process", "runs": "process_runs", "timers": "process_timers", "error": "process_error"},
    "roles": {"members": "role_members", "user": "user_roles", "diff": "role_diff"},
    "ci": {"check": "ci_check", "hierarchy": "ci_hierarchy", "lint": "ci_lint", "build": "ci_build",
           "backup": "ci_backup", "verify": "ci_verify", "push_all": "ci_push_all"},
}

FOLDED: set[str] = {tool for actions in FAMILIES.values() for tool in actions.values()}  # the flat names a family replaces
DELETED = {"run_tests"}  # gone from both lists


def kept(defined) -> set[str]:
    """The flat tools that stay under their own name in the `families` list."""
    return set(defined) - FOLDED - DELETED
