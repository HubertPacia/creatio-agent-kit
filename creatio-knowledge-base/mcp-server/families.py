"""The tool families of the `families` list (S52-T03): family -> {action -> the flat tool it dispatches to}. No server import:
server.py builds the dispatchers from this table, `.helpers/switch_tools.py` rewrites the skills by it."""

FAMILIES: dict[str, dict[str, str]] = {
    "recipe": {"search": "search_recipes", "get": "get_recipe", "api": "find_api", "overview": "kb_overview",
               "facts": "search_facts", "evidence": "fact_evidence"},
    "code_style": {"get": "get_code_style"},
    "describe": {"package": "describe_package", "brief": "describe_brief", "schema": "describe_schema", "item": "describe_item"},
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

def _capability(risk: str, scope: str, *requires: str, evidence: bool = False, tests: bool = False,
                write_risk: str = "", clio: bool = False) -> dict:
    return {"risk": risk, "scope": scope, "requires": requires, "produces_evidence": evidence,
            "may_read_secrets": scope == "site", "may_modify_tests": tests, "write_risk": write_risk, "clio": clio}


CAPABILITIES: dict[str, dict] = {
    **dict.fromkeys((
        "kb_overview", "search_recipes", "get_recipe", "find_api", "get_code_style", "search_facts", "fact_evidence",
        "describe_package", "describe_brief", "describe_item", "list_lookups", "resolve_caption", "find_schema",
        "find_text", "schema_deps", "schema_impact", "schema_diff", "review_download",
        "precommit_check", "ci_check", "ci_hierarchy", "ci_lint", "who_sets", "who_reads_message",
        "page_audit", "snapshot_compare", "resolve_uid", "tool_stats",
    ), _capability("read", "local")),
    **dict.fromkeys((
        "describe_schema", "merge_plan", "merge_layers", "merge_package", "describe_table",
        "env_odata", "process_runs", "process_timers", "process_error", "find_record",
        "record_context", "record_history", "lookup_values", "sample_records", "make_fixture",
        "shell_source", "role_members", "user_roles", "role_diff", "sys_setting", "schema_layers",
        "ci_verify",
    ), _capability("read", "site")),
    **dict.fromkeys(("column_transitions", "env_diff", "verify_pushed", "schema_snapshot", "ci_backup"),
                    _capability("read", "site", evidence=True)),
    "index_workspace": _capability("write", "local"),
    "ci_build": _capability("write", "local"),
    "cases_from_package": _capability("write", "local", evidence=True, tests=True),
    "report_gap": _capability("write", "local", evidence=True),
    "merge_run": _capability("write", "site", "kind:dev|test", evidence=True, tests=True, clio=True),
    "push_package": _capability("write", "site", "kind:dev|test", evidence=True, clio=True),
    "env_sql": _capability("read", "site", "kind:dev|test", evidence=True, write_risk="write"),
    "env_call": _capability("write", "site", "kind:dev|test"),
    "run_process": _capability("write", "site", "kind:dev|test", evidence=True),
    "fire_timer": _capability("write", "site", "kind:dev", evidence=True, clio=True),
    "set_feature": _capability("write", "site", "kind:dev", clio=True),
    "ci_deploy": _capability("destructive", "site", "kind:dev|test", "mayBreak", clio=True),
    "ci_push_all": _capability("write", "site", "kind:dev|test", evidence=True, clio=True),
}



def kept(defined) -> set[str]:
    """The flat tools that stay under their own name in the `families` list."""
    return set(defined) - FOLDED - DELETED
