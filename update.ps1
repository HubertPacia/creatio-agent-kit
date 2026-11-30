# Pull the kit, refresh the installed skill copies and stop its MCP servers so Claude starts the new code: `/mcp` in Claude Code (or a new session) brings them back.
$ErrorActionPreference = "Stop"
$root = $PSScriptRoot

git -C $root fetch --prune
git -C $root pull --ff-only
if (Get-Command py -ErrorAction SilentlyContinue) { py -3 "$root\agent_setup.py" --skills } else { python "$root\agent_setup.py" --skills }

$servers = @(Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -like "*$root*mcp-server\server.py*" })
foreach ($p in $servers) {
    Stop-Process -Id $p.ProcessId -Force
    "stopped $($p.ProcessId): $($p.CommandLine)"
}
if ($servers.Count -eq 0) { "no MCP server of the kit was running" }
"next: /mcp in Claude Code reconnects the servers (or start a new session)"
