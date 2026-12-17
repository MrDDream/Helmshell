"""Agents de code pris en charge : Claude Code, OpenAI Codex CLI et Google Antigravity CLI, côte à côte.

On choisit l'agent par projet (session interactive) et par tâche. Chaque agent a ses modes de
permission ; les libellés sont donnés en français et en anglais pour l'interface.

Le registre AGENTS est la seule liste des agents : sessions tmux, tâches, historique, limites du forfait,
notifications et réglages passent par lui. Claude Code reste l'agent de référence (Remote Control, ligne
d'état, hooks) : ses particularités vivent dans claude.py ; les autres agents exposent la même interface
(commandes, lecture de la sortie des tâches, historique, état lu à l'écran, limites).
"""
import os
import shutil

from . import config
from .i18n import _, lang
from .util import ApiError


def _resolvable(path):
    path = path or ""
    if not path:
        return False
    if os.sep in path:
        return os.path.isfile(path) and os.access(path, os.X_OK)
    return shutil.which(path) is not None


def _mode(id_, label_fr, label_en, hint_fr, hint_en):
    return {"id": id_, "label_fr": label_fr, "label_en": label_en, "hint_fr": hint_fr, "hint_en": hint_en}


def _localized(modes):
    """Modes servis à l'interface : label_fr/label_en/hint_fr/hint_en, plus label et hint dans la langue réglée."""
    suffix = "_fr" if lang() == "fr" else "_en"
    return [dict(m, label=m["label" + suffix], hint=m["hint" + suffix]) for m in modes]


class Agent:
    """Interface commune. Les méthodes d'historique et de limites renvoient des listes vides par défaut."""
    id = ""
    label = ""
    short = ""             # nom court (boutons, notifications)
    tmux_prefix = ""       # préfixe des sessions tmux du dépôt (« codex-Atlas »)
    bin_key = ""           # réglage du binaire
    mode_key = ""          # réglage du mode par défaut
    usage_key = ""         # réglage : minutes entre deux lectures des limites en tâche de fond
    logo_invert = False    # logo noir : inversé en thème sombre
    remote_control = False  # session pilotable à distance (commande /remote-control dans le TUI)
    rc_home = ""           # site où l'on retrouve les sessions pilotables
    rc_site = ""           # son nom court, pour les boutons
    report_mode = ""       # mode « lecture » (rapport de nettoyage, message de commit)
    trust_files = ()       # fichiers d'un dépôt qui font exécuter quelque chose à l'agent
    _MODES = []

    def bin(self):
        return config.get(self.bin_key)

    def available(self):
        return _resolvable(self.bin())

    def modes(self):
        return _localized(self._MODES)

    def mode_ids(self):
        return {m["id"] for m in self._MODES}

    def default_mode(self):
        m = config.get(self.mode_key)
        return m if m in self.mode_ids() else "auto"

    # Session interactive (tmux) et tâches de fond
    def interactive_cmd(self, path, mode=None, cont=False, resume_id=None, rc=False):
        raise NotImplementedError

    def rc_state(self, screen):
        """Remote Control lu à l'écran : (lien affiché ou "", actif ? True/False/None si rien de lisible)."""
        return "", None

    def exec_cmd(self, path, mode=None):
        raise NotImplementedError

    def parse_exec(self, lines):
        raise NotImplementedError

    def commit_message(self, path, prompt):
        raise NotImplementedError

    # État d'une session interactive : lu à l'écran du TUI, contexte lu dans ses fichiers
    def screen_state(self, text):
        return "", ""

    def session_context(self, path, since=0):
        return None

    def live_status(self, path, since, screen):
        """(statut, question) d'une session interactive ouverte : par défaut, lus à l'écran."""
        return self.screen_state(screen)

    # Historique des conversations
    def history(self, slug, limit=8):
        return []

    def history_all(self, root, limit=20):
        return []

    def transcript(self, slug, sid):
        raise ApiError(_("Session introuvable"), 404)

    def find(self, slug, sid):
        return None

    # Limites du forfait : lecture directe (raw) + mise en forme, ou dernières limites connues
    def has_usage(self):
        return bool(self.usage_key)

    def read_live_limits(self):
        raise NotImplementedError

    def limits_out(self, raw, updated):
        return {"plan": "", "updated": updated, "limits": []}

    def last_limits(self):
        return None

    def public(self, recheck=False):
        return {"id": self.id, "label": self.label, "short": self.short, "available": self.available(),
                "bin": self.bin(), "modes": self.modes(), "default_mode": self.default_mode(),
                "logo_invert": self.logo_invert, "remote_control": self.remote_control,
                "rc_home": self.rc_home, "rc_site": self.rc_site,
                "report_mode": self.report_mode, "usage": self.has_usage()}


class Claude(Agent):
    id = "claude"
    label = "Claude Code"
    short = "Claude"
    tmux_prefix = ""
    bin_key = "claude_bin"
    mode_key = "default_mode"
    usage_key = "usage_every"
    remote_control = True
    rc_home = "https://claude.ai/code"
    rc_site = "claude.ai"
    report_mode = "plan"
    trust_files = (".claude/settings.json", ".claude/settings.local.json", ".mcp.json")
    _MODES = [
        _mode("default", "Demander à chaque action", "Ask before each action",
              "Tu valides chaque modification et commande", "You approve every edit and command"),
        _mode("acceptEdits", "Accepter les modifications", "Accept edits",
              "Fichiers modifiés librement, commandes validées", "Files are edited freely, commands need approval"),
        _mode("plan", "Plan d’abord", "Plan first",
              "Claude propose un plan avant de toucher au code", "Claude proposes a plan before touching the code"),
        _mode("auto", "Automatique", "Automatic",
              "Claude avance seul, avec des garde-fous de sécurité", "Claude works on its own, with safety guardrails"),
        _mode("dontAsk", "Ne rien demander", "Don't ask",
              "Refuse ce qui n’est pas déjà autorisé, sans poser de question",
              "Denies anything not already allowed, without asking"),
    ]

    def mode_ids(self):
        from . import claude
        return claude.MODES

    def default_mode(self):
        from . import claude
        m = config.get("default_mode")
        return m if m in claude.MODES else "default"

    def exec_cmd(self, path, mode=None):
        return [self.bin(), "-p", "--permission-mode", mode or self.default_mode(),
                "--output-format", "stream-json", "--verbose"]

    def parse_exec(self, lines):
        from . import tasks
        return tasks.parse_claude(lines)

    def commit_message(self, path, prompt):
        from .util import child_env, run
        # Le diff vient du dépôt : Claude répond sans outils, sans les réglages, hooks ni serveurs MCP du dépôt
        code, out = run([self.bin(), "-p", "--model", "haiku", "--restricted", "--strict-mcp-config",
                         "--tools", ""], cwd=str(path), timeout=180, input=prompt, env=child_env())
        if code != 0:
            raise ApiError(_("Claude n'a pas pu répondre : {output}", output=out[-500:]))
        return out

    def history(self, slug, limit=8):
        from . import projects
        return [dict(c, agent="claude") for c in projects.transcripts(slug, limit)]

    def transcript(self, slug, sid):
        from . import projects
        return dict(projects.transcript(slug, sid), agent="claude")

    def find(self, slug, sid):
        from . import claude, projects
        if not claude.UUID_RE.match(sid or ""):
            return None
        f = projects._transcript_dir(slug) / f"{sid}.jsonl"
        return f if f.is_file() else None


class Codex(Agent):
    id = "codex"
    label = "Codex"
    short = "Codex"
    tmux_prefix = "codex-"
    bin_key = "codex_bin"
    mode_key = "codex_default_mode"
    usage_key = "codex_usage_every"
    logo_invert = True
    report_mode = "read-only"
    trust_files = (".codex/config.toml",)
    _MODES = [
        _mode("read-only", "Lecture seule", "Read only",
              "Codex lit le projet et demande avant de modifier ou d’exécuter quoi que ce soit",
              "Codex reads the project and asks before editing or running anything"),
        _mode("auto", "Automatique", "Automatic",
              "Modifie et exécute dans le dossier du projet ; demande avant d’en sortir (réseau, autres dossiers)",
              "Edits and runs commands inside the project folder; asks before going further (network, other folders)"),
        _mode("full-access", "Accès complet", "Full access",
              "Ni bac à sable ni validation : Codex agit avec tous tes droits",
              "No sandbox, no approvals: Codex acts with all your permissions"),
    ]

    def mode_ids(self):
        from . import codex
        return set(codex.MODES)

    def default_mode(self):
        from . import codex
        return codex.default_mode()

    def interactive_cmd(self, path, mode=None, cont=False, resume_id=None, rc=False):
        from . import codex
        # `codex resume --last` sans session interactive passée dans ce dossier s'arrête sur une erreur :
        # on démarre alors une session neuve.
        if cont and not codex.has_interactive(path):
            cont = False
        return codex.cmd_interactive(path, mode, cont, resume_id)

    def exec_cmd(self, path, mode=None):
        from . import codex
        return codex.cmd_exec(path, mode)

    def parse_exec(self, lines):
        from . import codex
        return codex.parse_exec(lines)

    def commit_message(self, path, prompt):
        # Bac à sable en lecture seule, session non enregistrée (--ephemeral), réponse = dernier message
        from . import codex
        from .util import child_env, run
        cmd = [self.bin(), "exec", "--json", "--skip-git-repo-check", "-s", "read-only", "--ephemeral",
               "-C", str(path), "-"]
        code, out = run(cmd, cwd=str(path), timeout=180, input=prompt, env=child_env())
        text = codex.last_message(out)
        if code != 0 or not text:
            raise ApiError(_("Codex n'a pas pu répondre : {output}", output=out[-500:]))
        return text

    def screen_state(self, text):
        from . import codex
        return codex.screen_state(text)

    def session_context(self, path, since=0):
        from . import codex
        return codex.session_context(path, since)

    def history(self, slug, limit=8):
        from . import codex, projects
        return codex.history(projects.project_dir(slug), limit)

    def history_all(self, root, limit=20):
        from . import codex
        if not self.available() and not codex.home().is_dir():
            return []
        return codex.history_all(root, limit)

    def transcript(self, slug, sid):
        from . import codex, projects
        return codex.transcript(projects.project_dir(slug), sid)

    def find(self, slug, sid):
        from . import codex, projects
        return codex.find(projects.project_dir(slug), sid)

    def read_live_limits(self):
        from . import codex
        return codex.read_live_limits()

    def limits_out(self, raw, updated):
        from . import codex
        return codex._limits_out(raw, updated)

    def last_limits(self):
        from . import codex
        return codex.rate_limits()

    def public(self, recheck=False):
        out = super().public(recheck)
        if out["available"]:
            # Bac à sable de Codex utilisable sur l'hôte ? (sinon les modes Lecture seule et Automatique
            # refusent toutes les commandes)
            from . import codex
            out["sandbox"] = codex.sandbox_check(force=recheck)
        return out


class Antigravity(Agent):
    id = "antigravity"
    label = "Antigravity"
    short = "Antigravity"
    tmux_prefix = "agy-"
    bin_key = "antigravity_bin"
    mode_key = "antigravity_default_mode"
    usage_key = "antigravity_usage_every"
    remote_control = True
    rc_home = "https://antigravity.google.com"
    rc_site = "antigravity.google.com"
    report_mode = "plan"
    trust_files = (".agents/hooks.json", ".agents/mcp_config.json", ".agents/plugins")
    _MODES = [
        _mode("plan", "Plan d’abord", "Plan first",
              "Antigravity propose un plan avant de toucher au code",
              "Antigravity proposes a plan before touching the code"),
        _mode("accept-edits", "Accepter les modifications", "Accept edits",
              "Fichiers modifiés librement, commandes validées (en tâche de fond : refusées)",
              "Files are edited freely, commands need approval (in background tasks: denied)"),
        _mode("auto", "Automatique", "Automatic",
              "Antigravity avance seul et ne demande que pour les actions risquées",
              "Antigravity works on its own and only asks for risky actions"),
        _mode("full-access", "Accès complet", "Full access",
              "Aucune validation : Antigravity agit avec tous tes droits",
              "No approvals: Antigravity acts with all your permissions"),
    ]

    def public(self, recheck=False):
        out = super().public(recheck)
        if out["available"]:
            # Mode auto d'agy utilisable sur l'hôte ? (sinon agy repasse en mode « demander »)
            from . import antigravity
            out["sandbox"] = antigravity.auto_check()
        return out

    def mode_ids(self):
        from . import antigravity
        return set(antigravity.MODES)

    def default_mode(self):
        from . import antigravity
        return antigravity.default_mode()

    def interactive_cmd(self, path, mode=None, cont=False, resume_id=None, rc=False):
        from . import antigravity
        return antigravity.cmd_interactive(path, mode, cont, resume_id, rc)

    def rc_state(self, screen):
        from . import antigravity
        return antigravity.rc_state(screen)

    def exec_cmd(self, path, mode=None):
        from . import antigravity
        return antigravity.cmd_exec(path, mode)

    def parse_exec(self, lines):
        from . import antigravity
        return antigravity.parse_exec(lines)

    def commit_message(self, path, prompt):
        from . import antigravity
        return antigravity.commit_message(path, prompt)

    def screen_state(self, text):
        from . import antigravity
        return antigravity.screen_state(text)

    def session_context(self, path, since=0):
        from . import antigravity
        return antigravity.session_context(path, since)

    def live_status(self, path, since, screen):
        # Ligne d'état d'agy (agent_state, validation en attente), sinon l'écran
        from . import antigravity
        return antigravity.live_status(path, since, screen)

    def history(self, slug, limit=8):
        from . import antigravity, projects
        return antigravity.history(projects.project_dir(slug), limit)

    def history_all(self, root, limit=20):
        from . import antigravity
        return antigravity.history_all(root, limit)

    def transcript(self, slug, sid):
        from . import antigravity, projects
        return antigravity.transcript(projects.project_dir(slug), sid)

    def find(self, slug, sid):
        from . import antigravity, projects
        return antigravity.find(projects.project_dir(slug), sid)

    def read_live_limits(self):
        from . import antigravity
        return antigravity.read_live_limits()

    def limits_out(self, raw, updated):
        from . import antigravity
        return antigravity.limits_out(raw, updated)

    def last_limits(self):
        from . import antigravity
        return antigravity.last_limits()


AGENTS = {a.id: a for a in (Claude(), Codex(), Antigravity())}


def get(agent_id):
    """Agent par son identifiant ("claude" si vide) ; erreur 400 si inconnu."""
    agent = AGENTS.get(agent_id or "claude")
    if not agent:
        raise ApiError(_("Agent inconnu"))
    return agent


def check_mode(agent_id, mode):
    """Mode de permission valide pour cet agent (mode vide = mode par défaut de l'agent)."""
    agent = get(agent_id)
    if not mode:
        return agent.default_mode()
    if mode not in agent.mode_ids():
        raise ApiError(_("Mode de permission inconnu"))
    return mode


def require(agent_id):
    """L'agent, s'il est installé ; sinon une erreur claire."""
    agent = get(agent_id)
    if not agent.available():
        raise ApiError(_("{label} n'est pas installé sur ce serveur (commande introuvable : {bin})",
                         label=agent.label, bin=agent.bin()))
    return agent


def default_agent():
    """Agent choisi dans les réglages s'il est installé, sinon le premier installé, sinon Claude."""
    wanted = config.get("default_agent") or ""
    if wanted in AGENTS and AGENTS[wanted].available():
        return wanted
    for aid, agent in AGENTS.items():
        if agent.available():
            return aid
    return "claude"


def others():
    """Agents autres que Claude Code (sessions et réglages « génériques »)."""
    return [a for a in AGENTS.values() if a.id != "claude"]


def public_info(recheck=False):
    return {
        "default_agent": default_agent(),
        "setting": config.get("default_agent") or "",
        "agents": [a.public(recheck) for a in AGENTS.values()],
    }
