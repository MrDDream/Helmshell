#!/usr/bin/env python3
"""Ligne d'état des sessions Antigravity (`agy`) lancées par Helmshell.

agy appelle ce script quand l'état de l'agent change (au plus toutes les 300 ms), avec en entrée un JSON :
conversation_id, cwd, agent_state (idle, working, tool_use, reviewing…), tool_confirmation_pending,
context_window (used_percentage, context_window_size…), quota (par compartiment : remaining_fraction,
reset_time…), plan_tier, transcript_path. Le script garde ces chiffres pour Helmshell (état de la session,
contexte, limites du forfait) et affiche une ligne courte, sous la ligne d'état d'agy (stack_with_default).
Bibliothèque standard uniquement : il tourne sur l'hôte, en dehors de Helmshell.
"""
import json
import os
import sys
import time
from pathlib import Path

DATA = Path(os.environ.get("HELMSHELL_DATA") or Path.home() / ".config" / "helmshell") / "usage"


def write(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False))
    os.replace(tmp, path)


def french():
    try:
        return json.loads((DATA.parent / "config.json").read_text()).get("language") == "fr"
    except (OSError, ValueError, AttributeError):
        return False


def main():
    try:
        d = json.load(sys.stdin)
    except ValueError:
        print("")
        return
    if not isinstance(d, dict):
        print("")
        return
    now = time.time()
    cid = "".join(c for c in str(d.get("conversation_id") or d.get("session_id") or "") if c.isalnum() or c in "-_")[:80]
    ctx = d.get("context_window") if isinstance(d.get("context_window"), dict) else {}
    try:
        if cid:
            write(DATA / "antigravity" / f"{cid}.json", {
                "t": now, "id": cid, "cwd": d.get("cwd") or (d.get("workspace") or {}).get("current_dir"),
                "model": (d.get("model") or {}).get("display_name"), "context": ctx,
                "state": d.get("agent_state") or "", "pending": bool(d.get("tool_confirmation_pending")),
                "title": d.get("conversation_title") or "", "transcript": d.get("transcript_path") or ""})
        if isinstance(d.get("quota"), dict) and d["quota"]:
            write(DATA / "antigravity_quota.json", {"t": now, "quota": d["quota"], "plan": d.get("plan_tier") or ""})
    except OSError:
        pass
    # Ligne affichée sous celle d'agy : contexte utilisé (le reste est déjà dans la ligne d'agy)
    used = ctx.get("used_percentage")
    if isinstance(used, (int, float)):
        print(f"Helmshell · {'contexte' if french() else 'context'} {round(used)}{' %' if french() else '%'}")
    else:
        print("Helmshell")


if __name__ == "__main__":
    main()
