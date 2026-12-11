#!/usr/bin/env python3
"""Clear stale agent_database_leases rows before the gateway starts.

A lease row whose owner process is gone (dead pid, or pid reused with a
different process start time) would otherwise force a full SQLite
integrity_check on every agent database open at boot (stale-lease-full gate),
adding seconds to the first WhatsApp reply after each restart.
"""
import os, sqlite3, sys, time

DB = os.path.expanduser("~/.openclaw/state/openclaw.sqlite")

def proc_start_ticks(pid):
    try:
        with open(f"/proc/{pid}/stat", "rb") as f:
            data = f.read()
        # field 22 (1-indexed) = starttime; comm may contain spaces -> split after last ')'
        return int(data[data.rindex(b")") + 2:].split()[19])
    except (FileNotFoundError, ProcessLookupError, ValueError, IndexError):
        return None

def main():
    if not os.path.exists(DB):
        return 0
    con = sqlite3.connect(DB, timeout=10)
    try:
        rows = con.execute(
            "SELECT lease_id, agent_id, path, owner_pid, owner_start_time FROM agent_database_leases"
        ).fetchall()
        stale = []
        for lease_id, agent_id, path, pid, start in rows:
            if pid is None:
                stale.append(lease_id); continue
            ticks = proc_start_ticks(int(pid))
            if ticks is None:
                stale.append(lease_id); continue
            if start is not None and int(start) > 0 and ticks != int(start):
                stale.append(lease_id)
        if stale:
            q = ",".join("?" * len(stale))
            con.execute(f"DELETE FROM agent_database_leases WHERE lease_id IN ({q})", stale)
            con.commit()
            print(f"cleared {len(stale)} stale agent lease(s): {stale}", flush=True)
        else:
            print("no stale agent leases", flush=True)
    finally:
        con.close()
    return 0

if __name__ == "__main__":
    sys.exit(main())
