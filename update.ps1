# Pull the kit, refresh the installed skill copies and stop its MCP servers so Claude starts the new code: `/mcp` in Claude Code (or a new session) brings them back.
$ErrorActionPreference = "Stop"
$root = $PSScriptRoot

git -C $root fetch --prune
git -C $root pull --ff-only
# --skills reads the profile stored by `agent_setup.py --profile` (~/.claude/creatio-agent-kit.json), so a pull keeps lite or team.
if (Get-Command py -ErrorAction SilentlyContinue) { py -3 "$root\agent_setup.py" --skills } else { python "$root\agent_setup.py" --skills }
# --deps reinstalls the servers' venvs from their hash-pinned requirements.lock (pip --require-hashes), so a pull that moved a lock is applied.
if (Get-Command py -ErrorAction SilentlyContinue) { py -3 "$root\agent_setup.py" --deps } else { python "$root\agent_setup.py" --deps }

$servers = @(Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -like "*$root*mcp-server\server.py*" })
foreach ($p in $servers) {
    Stop-Process -Id $p.ProcessId -Force
    "stopped $($p.ProcessId): $($p.CommandLine)"
}
if ($servers.Count -eq 0) { "no MCP server of the kit was running" }
"next: /mcp in Claude Code reconnects the servers (or start a new session)"
if (Get-Command py -ErrorAction SilentlyContinue) { py -3 "$root\agent_setup.py" --doctor } else { python "$root\agent_setup.py" --doctor }
