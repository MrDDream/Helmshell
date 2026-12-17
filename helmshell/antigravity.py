"""Google Antigravity CLI (`agy`), troisième agent à côté de Claude Code et de Codex.

Construction des commandes (session interactive dans tmux, tâches en mode « print » avec la sortie
stream-json), lecture de cette sortie, historique des conversations, état des sessions et limites du forfait.

Sources : documentation officielle (antigravity.google/docs/cli : headless, statusline, conversations) et
agy 1.5.28 (options de `agy --help`, schéma de ~/.gemini/antigravity-cli/conversation_summaries.db).
- Tâche : la consigne arrive sur l'entrée standard ; sans -p, agy passe alors en mode « print ».
  Une action qui demanderait une validation y est refusée sans question (avis sur stderr).
- Sortie stream-json : {"event": "init" | "step_update" | "result", …}.
- État d'une session interactive : agy n'écrit pas de fichier d'état comme Claude, mais sa ligne d'état
  (`statusLine`, passée par --settings pour la seule session) reçoit agent_state, tool_confirmation_pending,
  context_window et quota : helmshell/agy_statusline.py les garde dans ~/.config/helmshell/usage/antigravity/.
"""
import json
import os
import re
import shlex
from pathlib import Path

from . import config
from .i18n import _

# Modes proposés -> options d'agy. Les trois premiers sont les modes d'agy (--mode) ; « accès complet »
# approuve tout (--dangerously-skip-permissions).
MODES = {
    "plan": ["--mode", "plan"],
    "accept-edits": ["--mode", "accept-edits"],
    "auto": ["--mode", "auto"],
    "full-access": ["--dangerously-skip-permissions"],
}
MODE_ORDER = ("plan", "accept-edits", "auto", "full-access")
DEFAULT_MODE = "auto"
SID_RE = re.compile(r"^[A-Za-z0-9_-]{8,80}$")
STATUSLINE = Path(__file__).resolve().parent / "agy_statusline.py"


USERNS_SYSCTL = Path("/proc/sys/kernel/apparmor_restrict_unprivileged_userns")
USERNS_FIX = "sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0"


def auto_check():
    """Le mode auto d'agy (bac à sable) est-il possible ici ? Sur Ubuntu 23.10+, AppArmor interdit par défaut les
    espaces de noms utilisateur : agy prévient sur stderr et repasse en mode « demander » (en tâche de fond, toute
    commande est alors refusée)."""
    try:
        restricted = USERNS_SYSCTL.read_text().strip() == "1"
    except OSError:
        restricted = False
    if not restricted:
        return {"ok": True}
    return {"ok": False, "fix": USERNS_FIX, "detail": "kernel.apparmor_restrict_unprivileged_userns = 1"}


def bin():  # noqa: A001 — même nom que dans le registre des agents
    return config.get("antigravity_bin")


def available():
    from .agents import _resolvable
    return _resolvable(bin())


def default_mode():
    m = config.get("antigravity_default_mode")
    return m if m in MODES else DEFAULT_MODE


def _mode(mode):
    return mode if mode in MODES else default_mode()


def _settings():
    """Réglages de la seule session (jamais enregistrés par agy) : ligne d'état de Helmshell, sous celle d'agy."""
    sl = {"type": "command", "command": f"python3 {shlex.quote(str(STATUSLINE))}", "stack_with_default": True}
    return json.dumps({"statusLine": sl}, separators=(",", ":"))


def cmd_interactive(path, mode=None, cont=False, resume_id=None, rc=False):
    """Commande du TUI. Reprise : --conversation <id>, ou --continue (dernière conversation du dossier, seulement
    s'il y en a une : sinon une session neuve). rc : Remote Control dès le démarrage."""
    cmd = [bin()] + MODES[_mode(mode)]
    if resume_id:
        cmd += ["--conversation", str(resume_id)]
    elif cont and has_conversation(path):
        cmd.append("--continue")
    if rc:
        cmd.append("--remote-control")
    return cmd + ["--settings", _settings()]


# --- Remote Control ----------------------------------------------------------------
# `/remote-control` (ou `agy --remote-control`) ouvre la session à antigravity.google.com ; agy l'annonce :
#   Remote control on for this session.
#   Open https://antigravity.google.com/r/<instance>[?p=c%2F<conversation>] on another device to take over.
# `/remote-control off` : « Remote control off. This machine is no longer reachable from other devices. »
# `/remote-control` sans argument active (ce n'est pas une bascule).
RC_URL_RE = re.compile(r"https://antigravity\.google\.com/r/[^\s'\"<>)\]│]+")
RC_EVENT_RE = re.compile(r"Remote control (on|off)\b", re.I)


def rc_state(screen):
    """(dernier lien affiché, actif ?) d'après le dernier message Remote Control de l'écran ; None si aucun."""
    ev = list(RC_EVENT_RE.finditer(screen or ""))
    if not ev:
        return "", None
    last = ev[-1]
    if last.group(1).lower() == "off":
        return "", False
    urls = RC_URL_RE.findall(screen[last.end():])
    return (urls[0].rstrip(".,") if urls else ""), True


def cmd_exec(path, mode=None):
    """Tâche non interactive : consigne sur l'entrée standard, évènements stream-json sur stdout."""
    return [bin(), "--output-format", "stream-json"] + MODES[_mode(mode)]


# --- Sortie stream-json ------------------------------------------------------------
# {"event":"init","conversation_id":…,"init":{"cwd","tools","permission_mode"}}
# {"event":"step_update","step_update":{"conversation_id","step_index","state":"ACTIVE"|"DONE",
#    "step_type":"user_input"|"agent_response"|"tool"|"checkpoint","tool_name"?,"text_delta"?,
#    "tool_info"?:{"name","parameters","output","error"?:{"type","message"}},"usage"?}}
# {"event":"result","result":{"conversation_id","status":"SUCCESS"|"ERROR"|…,"response","error"?,
#    "duration_seconds","num_turns","usage":{…}}}

FILE_TOOLS = {"write_to_file", "write_file", "replace_file_content", "multi_replace_file_content", "edit_file"}

# Les réponses d'agy pointent les fichiers par des liens file:// (inutilisables dans le navigateur) :
# « [calc.py](file:///…/calc.py#L5-L6) » devient « `calc.py` »
FILE_LINK_RE = re.compile(r"\[([^\]\n]+)\]\(file://[^)\s]+\)")


def _clean(text):
    return FILE_LINK_RE.sub(lambda m: m.group(1) if m.group(1).startswith("`") else f"`{m.group(1)}`", text)


def _tool_label(name):
    """Nom affiché d'un outil d'agy (mêmes libellés que pour Codex)."""
    if name == "run_command":
        return _("Commande")
    if name in FILE_TOOLS:
        return _("Fichiers")
    if name in ("read_file", "view_file", "list_dir"):
        return _("Lecture")
    if name == "search_web":
        return _("Recherche web")
    return name


def _tool_detail(params, cwd=""):
    """Détail lisible d'un appel d'outil : commande, fichier (relatif au projet), motif, adresse…"""
    if not isinstance(params, dict):
        return str(params or "")[:200]
    low = {str(k).lower(): v for k, v in params.items()}
    for key in ("commandline", "command", "cmd", "targetfile", "absolutepath", "file_path", "path", "file",
                "query", "pattern", "url", "searchpath", "directorypath"):
        v = low.get(key)
        if isinstance(v, (str, int, float)) and str(v):
            v = str(v)
            if cwd and v.startswith(cwd.rstrip("/") + "/"):
                v = v[len(cwd.rstrip("/")) + 1:]
            return v.replace("\n", " ")[:200]
    return ""


# Journal interne d'agy sur stderr (format glog : « W1210 11:04:56.925442 1 fichier.go:699] … »)
GLOG_RE = re.compile(r"^[IWEF]\d{4} \d\d:\d\d:\d\d\.\d+\s+\d+ \S+:\d+\]")


def parse_exec(lines):
    """Résumé de la sortie stream-json, même forme que tasks._parse : (évènements, résultat ou None)."""
    events, done_tools, notes = [], set(), []
    text, last_text, result, cwd = "", "", None, ""
    for line in lines:
        line = (line or "").strip()
        if not line or GLOG_RE.match(line):
            continue
        try:
            e = json.loads(line)
        except ValueError:
            e = None
        if not isinstance(e, dict) or "event" not in e:
            events.append({"k": "text", "t": line[:2000]})  # stderr d'agy (refus d'une action, avertissements)
            notes.append(line[:2000])
            continue
        kind = e.get("event")
        if kind == "init":
            init = e.get("init") if isinstance(e.get("init"), dict) else {}
            cwd = str(init.get("cwd") or "")
        elif kind == "step_update":
            s = e.get("step_update") or {}
            if not isinstance(s, dict):
                continue
            st = s.get("step_type")
            if st == "agent_response":
                text += str(s.get("text_delta") or "")
                if s.get("state") == "DONE":
                    if text.strip():
                        last_text = _clean(text.strip())
                        events.append({"k": "text", "t": last_text[:6000]})
                    text = ""
            elif st == "tool":
                info = s.get("tool_info") if isinstance(s.get("tool_info"), dict) else {}
                key = (s.get("conversation_id"), s.get("step_index"))
                if key in done_tools or (s.get("state") != "DONE" and not info):
                    continue
                done_tools.add(key)
                name = str(info.get("name") or s.get("tool_name") or "")
                events.append({"k": "tool", "name": _tool_label(name), "detail": _tool_detail(info.get("parameters"), cwd)})
                err = info.get("error")
                if isinstance(err, dict) and err.get("message"):
                    events.append({"k": "text", "t": _("Erreur : {message}", message=str(err["message"])[:2000])})
        elif kind == "result":
            r = e.get("result") or {}
            if not isinstance(r, dict):
                continue
            ok = r.get("status") == "SUCCESS"
            msg = _clean(str(r.get("response") or "").strip()) or last_text
            denied = [d for d in (r.get("denied_actions") or []) if isinstance(d, dict)]
            if denied:
                names = ", ".join(sorted({str(d.get("display_name") or d.get("action") or "?") for d in denied}))
                note = _("Actions refusées : {actions}. En tâche de fond, Antigravity ne peut pas demander ta "
                         "validation : choisis Accès complet, ou autorise-les dans les réglages d'agy.", actions=names)
                events.append({"k": "text", "t": note})
                msg = f"{msg}\n\n{note}" if msg else note
            elif not msg and notes:
                msg = notes[-1]
            if not ok:
                msg = str(r.get("error") or "").strip() or msg or str(r.get("status") or _("Échec du tour"))
                events.append({"k": "text", "t": _("Erreur : {message}", message=msg[:2000])})
            result = {"text": msg[:8000], "error": not ok, "is_error": not ok, "cost": None,
                      "turns": r.get("num_turns") or 0, "duration": r.get("duration_seconds") or 0,
                      "usage": r.get("usage") if isinstance(r.get("usage"), dict) else None,
                      "conversation_id": r.get("conversation_id") or ""}
    if text.strip() and result is None:
        events.append({"k": "text", "t": text.strip()[:6000]})  # réponse en cours
    return events[-400:], result


def commit_message(path, prompt):
    """Message de commit : agy en mode plan (rien n'est modifié), puis la conversation est effacée."""
    from .util import ApiError, child_env, run
    code, out = run([bin(), "--output-format", "stream-json", "--mode", "plan", "--disable-slash-commands"],
                    cwd=str(path), timeout=180, input=prompt, env=child_env())
    _x, res = parse_exec(out.splitlines())
    if res and res.get("conversation_id") and SID_RE.match(res["conversation_id"]):
        run([bin(), "conversations", "clean", "--yes", res["conversation_id"]], cwd=str(path), timeout=30,
            env=child_env())
    if code != 0 or not res or res["error"] or not res["text"]:
        raise ApiError(_("Antigravity n'a pas pu répondre : {output}", output=((res or {}).get("text") or out)[-500:]))
    return res["text"]


# --- Historique des conversations ----------------------------------------------------
# ~/.gemini/antigravity-cli/conversation_summaries.db (SQLite), table conversation_summaries :
#   conversation_id, title, preview, step_count, last_modified_time, workspace_uris, source,
#   parent_conversation_id, last_user_input_time…
# Texte des messages : table plein texte conversations_fts (user_body, agent_body par morceau).

MAX_ROWS = 400


def home():
    return Path(os.environ.get("ANTIGRAVITY_CLI_HOME") or config.HOME / ".gemini" / "antigravity-cli")


def _db():
    return home() / "conversation_summaries.db"


def _query(sql, args=()):
    """Lecture seule de la base d'agy (qui peut écrire en même temps) ; [] si elle manque ou est illisible."""
    import sqlite3
    f = _db()
    if not f.is_file():
        return []
    try:
        con = sqlite3.connect(f"file:{f}?mode=ro", uri=True, timeout=2)
        try:
            con.row_factory = sqlite3.Row
            return [dict(r) for r in con.execute(sql, args)]
        finally:
            con.close()
    except sqlite3.Error:
        return []


PATH_RE = re.compile(r"(?:file://)?(/[^\s\",;\]\[]+)")


def _paths(uris):
    """Dossiers d'une conversation (workspace_uris : liste JSON, ou texte avec des file:///…)."""
    from urllib.parse import unquote
    raw = uris or ""
    try:
        v = json.loads(raw)
        items = v if isinstance(v, list) else [v]
        raw = " ".join(str(x) for x in items)
    except (ValueError, TypeError):
        pass
    return [unquote(m.group(1)).rstrip("/") or "/" for m in PATH_RE.finditer(raw)]


def _same_dir(a, b):
    try:
        return Path(a).resolve() == Path(b).resolve()
    except (OSError, ValueError):
        return False


def _ts(v):
    """last_modified_time (date SQLite, texte ISO) -> secondes depuis 1970."""
    from datetime import datetime, timezone
    if isinstance(v, (int, float)):
        return v / 1000 if v > 1e12 else float(v)
    s = str(v or "").strip()
    if not s:
        return 0.0
    s = re.sub(r"(\.\d{6})\d+", r"\1", s.replace(" ", "T", 1)).replace("Z", "+00:00")
    s = re.sub(r"([+-]\d{2})(\d{2})$", r"\1:\2", s)
    try:
        d = datetime.fromisoformat(s)
    except ValueError:
        return 0.0
    if d.tzinfo is None:
        d = d.replace(tzinfo=timezone.utc)
    return d.timestamp()


def _rows():
    return _query("SELECT conversation_id, title, preview, step_count, last_modified_time, workspace_uris, source, "
                  "parent_conversation_id FROM conversation_summaries WHERE parent_conversation_id = '' "
                  "ORDER BY last_modified_time DESC LIMIT ?", (MAX_ROWS,))


INIT_RE = re.compile(r'"event"\s*:\s*"init"\s*,\s*"conversation_id"\s*:\s*"([\w-]+)"')
_tasks_cache = {"key": None, "ids": set()}


def _task_ids():
    """Conversations ouvertes par les tâches de fond de Helmshell (agy laisse `source` vide en mode print) :
    lues dans l'évènement init du journal de chaque tâche."""
    d = config.DATA_DIR / "taches"
    try:
        files = sorted(d.glob("*.jsonl"))
        key = (len(files), max((f.stat().st_mtime for f in files), default=0))
    except OSError:
        return set()
    if key == _tasks_cache["key"]:
        return _tasks_cache["ids"]
    ids = set()
    for f in files[-500:]:
        try:
            with open(f, encoding="utf-8", errors="replace") as fh:
                m = INIT_RE.search(fh.read(65536))
        except OSError:
            continue
        if m:
            ids.add(m.group(1))
    _tasks_cache.update(key=key, ids=ids)
    return ids


def _is_task(row):
    return (str(row.get("conversation_id")) in _task_ids()
            or bool(re.search(r"print|headless|stream|non.?interactive", str(row.get("source") or ""), re.I)))


def _entry(row):
    title = (str(row.get("title") or "").strip() or str(row.get("preview") or "").strip()).splitlines()
    if title:  # le mode plan préfixe la demande de « /plan »
        title[0] = re.sub(r"^/(plan|ask)\s+", "", title[0])
    return {"id": str(row["conversation_id"]), "title": (title[0][:120] if title else "") or _("Session sans titre"),
            "mtime": _ts(row.get("last_modified_time")), "prompts": max(1, _user_turns(row)) if row.get("step_count") else 0,
            "size": 0, "agent": "antigravity", "task": _is_task(row)}


def _user_turns(row):
    """Nombre de messages de l'utilisateur, d'après l'index plein texte (1 si inconnu)."""
    # Colonnes de conversations_fts_content : c0 conversation_id, c1 chunk_index… c8 user_step_byte_offsets,
    # c9 agent_step_byte_offsets, c10 title, c11 workspace, c12 project, c13 user_body, c14 agent_body
    rows = _query("SELECT c8 AS offsets FROM conversations_fts_content WHERE c0 = ?", (row["conversation_id"],))
    n = 0
    for r in rows:
        try:
            v = json.loads(r.get("offsets") or "[]")
            n += len(v) if isinstance(v, list) else 0
        except (ValueError, TypeError):
            continue
    if not n:  # pas (encore) indexée : on compte les USER_INPUT du transcript
        f = _transcript_file(str(row["conversation_id"]))
        try:
            with open(f, encoding="utf-8", errors="replace") as fh:
                n = sum(1 for line in fh if '"USER_INPUT"' in line[:200])
        except (OSError, TypeError):
            n = 0
    return n or 1


def history(path, limit=8):
    """Conversations Antigravity passées dans ce dossier : [{id, title, mtime, prompts, size, agent, task}]."""
    out = []
    for row in _rows():
        if not any(_same_dir(p, path) for p in _paths(row.get("workspace_uris"))):
            continue
        out.append(_entry(row))
        if len(out) >= limit:
            break
    return out


def history_all(root, limit=20):
    """Conversations de tous les projets (dossiers directs de `root`) : [{…history, slug}], récentes d'abord."""
    try:
        base = Path(root).resolve()
    except OSError:
        return []
    out = []
    for row in _rows():
        slug = None
        for p in _paths(row.get("workspace_uris")):
            try:
                rel = Path(p).resolve().relative_to(base)
            except (ValueError, OSError):
                continue
            if len(rel.parts) == 1:
                slug = rel.parts[0]
                break
        if not slug or not row.get("step_count"):
            continue
        out.append(dict(_entry(row), slug=slug))
        if len(out) >= limit:
            break
    return out


def find(path, sid):
    """Ligne de la conversation `sid` si elle appartient à ce dossier, sinon None."""
    if not SID_RE.match(sid or ""):
        return None
    for row in _query("SELECT conversation_id, title, preview, step_count, last_modified_time, workspace_uris, source, "
                      "parent_conversation_id FROM conversation_summaries WHERE conversation_id = ?", (sid,)):
        if any(_same_dir(p, path) for p in _paths(row.get("workspace_uris"))):
            return row
    return None


def has_conversation(path):
    return any(any(_same_dir(p, path) for p in _paths(r.get("workspace_uris"))) for r in _rows())


def _transcript_file(sid):
    for base in (home(), config.HOME / ".gemini" / "antigravity"):
        f = base / "brain" / sid / ".system_generated" / "logs" / "transcript.jsonl"
        if f.is_file():
            return f
    return None


def _text_of(v):
    if isinstance(v, str):
        return v
    if isinstance(v, list):
        return "\n".join(_text_of(x) for x in v if x).strip()
    if isinstance(v, dict):
        for k in ("text", "content", "message", "parts", "items"):
            if v.get(k):
                return _text_of(v[k])
    return ""


REQUEST_RE = re.compile(r"<USER_REQUEST>\s*(.*?)\s*</USER_REQUEST>", re.S)


def _arg(v):
    """transcript.jsonl encode les arguments des outils en chaînes JSON (« "\\"ls\\"" ») : on les décode."""
    if isinstance(v, str) and len(v) >= 2 and v[0] == v[-1] == '"':
        try:
            return json.loads(v)
        except ValueError:
            return v
    return v


def _transcript_messages(f, cwd=""):
    """Messages d'un transcript.jsonl d'agy 1.5.28 : une étape par ligne, {step_index, source, type, status,
    created_at, content, tool_calls: [{name, args}]} ; types USER_INPUT, PLANNER_RESPONSE (réponse et appels
    d'outils), GENERIC (sortie d'un outil, ignorée). Lecture défensive : le format n'est pas documenté."""
    msgs = []
    with open(f, encoding="utf-8", errors="replace") as fh:
        for line in fh:
            try:
                e = json.loads(line)
            except ValueError:
                continue
            if not isinstance(e, dict):
                continue
            role = str(e.get("role") or e.get("type") or e.get("step_type") or "").lower()
            when = e.get("timestamp") or e.get("created_at") or ""
            if "user" in role:
                text = _text_of(e.get("content") or e.get("message") or e.get("text"))
                m = REQUEST_RE.search(text)
                text = m.group(1) if m else text
                if text.strip():
                    msgs.append({"role": "user", "text": text.strip()[:8000], "when": when})
            elif any(k in role for k in ("assistant", "agent", "model", "response", "planner")):
                text = _text_of(e.get("content") or e.get("message") or e.get("text") or e.get("response"))
                if text.strip():
                    msgs.append({"role": "assistant", "text": _clean(text.strip())[:8000], "when": when})
                for call in e.get("tool_calls") or []:
                    if not isinstance(call, dict):
                        continue
                    args = call.get("args") if isinstance(call.get("args"), dict) else {}
                    msgs.append({"role": "tool", "text": _tool_label(str(call.get("name") or "")) or _("Outil"),
                                 "detail": _tool_detail({k: _arg(v) for k, v in args.items()}, cwd), "when": when})
            elif "tool" in role:
                info = e.get("tool_info") if isinstance(e.get("tool_info"), dict) else e
                name = str(info.get("name") or e.get("tool_name") or "")
                msgs.append({"role": "tool", "text": _tool_label(name) or _("Outil"),
                             "detail": _tool_detail(info.get("parameters") or info.get("args")), "when": when})
    return msgs


def _index_messages(sid):
    """Repli : texte de la conversation dans l'index plein texte, morceau par morceau."""
    msgs = []
    for r in _query("SELECT c1 AS i, c13 AS user, c14 AS agent FROM conversations_fts_content WHERE c0 = ? "
                    "ORDER BY CAST(c1 AS INTEGER)", (sid,)):
        if str(r.get("user") or "").strip():
            msgs.append({"role": "user", "text": str(r["user"]).strip()[:8000], "when": ""})
        if str(r.get("agent") or "").strip():
            msgs.append({"role": "assistant", "text": str(r["agent"]).strip()[:8000], "when": ""})
    return msgs


def transcript(path, sid, limit=400):
    """Messages d'une conversation passée : même forme que projects.transcript."""
    from .util import ApiError
    row = find(path, sid)
    if not row:
        raise ApiError(_("Session introuvable"), 404)
    msgs = []
    f = _transcript_file(sid)
    if f:
        try:
            msgs = _transcript_messages(f, str(Path(path).resolve()))
        except OSError:
            msgs = []
    if not msgs:
        msgs = _index_messages(sid)
    return {"id": sid, "title": _entry(row)["title"], "messages": msgs[-limit:], "total": len(msgs),
            "agent": "antigravity"}


# --- État des sessions interactives -------------------------------------------------
# Fiches écrites par agy_statusline.py : ~/.config/helmshell/usage/antigravity/<conversation_id>.json
#   {"t", "id", "cwd", "model", "context", "state", "pending", "title", "transcript"}

BUSY_STATES = {"working", "tool_use", "initializing", "authenticating"}


def _cards():
    d = config.DATA_DIR / "usage" / "antigravity"
    try:
        files = sorted(d.glob("*.json"), key=lambda f: f.stat().st_mtime, reverse=True)
    except OSError:
        return []
    out = []
    for f in files[:60]:
        try:
            v = json.loads(f.read_text())
        except (OSError, ValueError):
            continue
        if isinstance(v, dict):
            out.append(v)
    return out


def _card(path, since=0):
    """Fiche la plus récente d'une session ouverte dans ce dossier après `since`, ou None."""
    for c in _cards():
        if (c.get("t") or 0) < since:
            break
        if c.get("cwd") and _same_dir(c["cwd"], path):
            return c
    return None


# Repli sur l'écran (ligne d'état absente : ancienne session, python3 introuvable sur l'hôte)
WAIT_RE = re.compile(r"Do you trust|Trust this (?:folder|workspace)|\bAllow\b.*\bDeny\b|\(y/n\)|\[y/N\]", re.I)
BUSY_RE = re.compile(r"esc to (?:interrupt|cancel)|ctrl\+c to interrupt", re.I)


def screen_state(text):
    lines = [ln for ln in (text or "").splitlines() if ln.strip()]
    tail = "\n".join(lines[-30:])
    if WAIT_RE.search(tail):
        if re.search(r"trust", tail, re.I):
            return "waiting", _("Faire confiance à ce dossier ?")
        return "waiting", _("Validation demandée")
    if BUSY_RE.search("\n".join(lines[-12:])):
        return "busy", ""
    return "idle", ""


def live_status(path, since, screen):
    """(statut, question) : d'après la ligne d'état d'agy, sinon d'après l'écran."""
    c = _card(path, since)
    if not c:
        return screen_state(screen)
    if c.get("pending") or c.get("state") == "reviewing":
        st, q = screen_state(screen)
        return "waiting", (q if st == "waiting" and q != _("Validation demandée") else "") or _("Validation demandée")
    if c.get("state") in BUSY_STATES:
        return "busy", ""
    return "idle", ""


def session_context(path, since=0):
    """Contexte de la session ouverte dans ce dossier : {used, size, tokens} ou None."""
    c = _card(path, since)
    ctx = (c or {}).get("context") or {}
    size = ctx.get("context_window_size") or 0
    used = ctx.get("used_percentage")
    if used is None:
        return None
    cur = ctx.get("current_usage") if isinstance(ctx.get("current_usage"), dict) else {}
    tokens = sum(int(cur.get(k) or 0) for k in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens"))
    if not tokens and size:
        tokens = round(size * float(used) / 100)
    return {"used": float(used), "size": size, "tokens": tokens}


# --- Limites du forfait --------------------------------------------------------------
# Ligne d'état : quota = {"<compartiment>": {"remaining_fraction" | "remaining_amount", "reset_time",
# "reset_in_seconds", "disabled"?}}, ex. "gemini-weekly". `agy usage --json` : même chose par groupe de modèles
# (structure non documentée : lecture défensive).

def _window(key, row):
    k = f"{key} {row.get('window') or ''} {row.get('period') or ''}".lower()
    if re.search(r"week|7d|seven", k):
        return 7 * 86400
    if re.search(r"5h|five|hour|session", k):
        return 5 * 3600
    if re.search(r"day|24h|daily", k):
        return 86400
    if re.search(r"month|30d", k):
        return 30 * 86400
    secs = row.get("window_seconds") or row.get("windowSeconds")
    return int(secs) if isinstance(secs, (int, float)) else 0


# Groupes de modèles connus par leur identifiant court (la ligne d'état ne donne pas leur nom)
GROUP_NAMES = {"gemini": "Gemini", "3p": "Claude, GPT"}


def _label(key, window, group=""):
    """« Semaine · Gemini » : fenêtre de la limite, puis groupe de modèles (nom donné par agy, sinon tiré de la clé)."""
    if group:
        group = re.sub(r"\s+models?$", "", group.strip(), flags=re.I)
        group = re.sub(r"\s+and\s+", ", ", group)
    else:
        short = re.sub(r"[-_ ]*(weekly|week|daily|day|monthly|month|5h|five[-_ ]?hours?|hourly|session)$", "",
                       str(key), flags=re.I).replace("-", " ").replace("_", " ").strip()
        group = GROUP_NAMES.get(short.lower(), short.title())
    base = (_("Session ({n} h)", n=5) if window == 5 * 3600 else _("Semaine") if window == 7 * 86400
            else _("Mois") if window >= 28 * 86400 else _("Limite"))
    return f"{base} · {group}" if group else base


def _used(row):
    """Pourcentage utilisé d'une limite (remaining_fraction 0-1, ou pourcentages)."""
    for k in ("remaining_fraction", "remainingFraction"):
        if isinstance(row.get(k), (int, float)):
            return max(0.0, min(100.0, 100 * (1 - float(row[k]))))
    for k in ("remaining_percent", "remainingPercent", "remaining_percentage"):
        if isinstance(row.get(k), (int, float)):
            return max(0.0, min(100.0, 100 - float(row[k])))
    for k in ("used_percent", "usedPercent", "used_percentage"):
        if isinstance(row.get(k), (int, float)):
            return max(0.0, min(100.0, float(row[k])))
    return None


def _buckets(raw):
    """(clé, objet, groupe) de chaque limite trouvée dans la réponse, quelle que soit sa forme.

    `agy usage --json` (1.5.28) : command.data.groups[] = {name, buckets: [{id, window, remaining_fraction,
    reset_time}]} ; la ligne d'état : quota = {<id>: {remaining_fraction, reset_time…}}."""
    out = []

    def walk(v, key="", group=""):
        if isinstance(v, dict):
            if _used(v) is not None:
                name = (v.get("bucket") or v.get("id") or v.get("model_group") or v.get("modelGroup")
                        or v.get("group") or v.get("name") or v.get("label") or key)
                out.append((str(name), v, group))
                return
            if isinstance(v.get("buckets"), list) and isinstance(v.get("name"), str):
                group = v["name"]
            for k, x in v.items():
                walk(x, k, group)
        elif isinstance(v, list):
            for x in v:
                walk(x, key, group)
    walk(raw)
    return out


def limits_out(raw, updated):
    """Limites au format de l'interface : {"plan", "updated", "limits": [{id, label, used, resets_at, window}]}."""
    from .usage import _epoch
    out = {"plan": "", "updated": updated, "limits": []}
    if isinstance(raw, dict):
        out["plan"] = str(raw.get("plan_tier") or raw.get("planTier") or raw.get("plan") or "")
    if not out["plan"]:  # `agy usage --json` ne donne pas le forfait : celui vu par la ligne d'état
        try:
            out["plan"] = str(json.loads((config.DATA_DIR / "usage" / "antigravity_quota.json").read_text())
                              .get("plan") or "")
        except (OSError, ValueError, AttributeError):
            pass
    seen = set()
    for key, row, group in _buckets(raw):
        if row.get("disabled"):
            continue
        used = _used(row)
        window = _window(key, row)
        lid = "agy_" + re.sub(r"[^a-z0-9]+", "_", key.lower()).strip("_")
        if lid in seen:
            continue
        seen.add(lid)
        reset = _epoch(row.get("reset_time") or row.get("resetTime") or row.get("resets_at"))
        if reset is None and isinstance(row.get("reset_in_seconds"), (int, float)):
            reset = updated + row["reset_in_seconds"]
        out["limits"].append({"id": lid, "label": _label(key, window, group), "used": round(used, 1),
                              "resets_at": reset, "window": window})
    out["limits"].sort(key=lambda x: (x["window"] or 10**9, x["label"]))
    return out


def last_limits():
    """Limites reçues par la ligne d'état au dernier échange, ou None."""
    f = config.DATA_DIR / "usage" / "antigravity_quota.json"
    try:
        d = json.loads(f.read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(d, dict) or not isinstance(d.get("quota"), dict):
        return None
    out = limits_out(d["quota"], d.get("t") or 0)
    out["plan"] = out["plan"] or str(d.get("plan") or "")
    return out


def read_live_limits(timeout=60):
    """`agy usage --json` : une requête au compte, sans message au modèle. Objet JSON, ou erreur."""
    from .util import child_env, run
    code, out = run([bin(), "usage", "--json"], cwd=str(config.DATA_DIR), timeout=timeout, env=child_env())
    start = out.find("{") if "{" in out else out.find("[")
    if code != 0 or start < 0:
        msg = out.strip().splitlines()[-1] if out.strip() else _("code {code}", code=code)
        raise RuntimeError(msg[:300])
    try:
        return json.loads(out[start:])
    except ValueError:
        raise RuntimeError(out.strip()[:300]) from None

