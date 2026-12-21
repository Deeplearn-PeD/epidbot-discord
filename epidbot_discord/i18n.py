"""The app's own messages, in English and Brazilian Portuguese.

EpidBot answers in whatever language the user picks (``/epidbot locale``);
this catalog only covers text the bot itself writes. Keys are looked up with
:func:`tr`; both locales must define every key and the same placeholders
(checked by tests).
"""

from typing import Any

#: Locales the app's own messages are written in.
UI_LOCALES: tuple[str, ...] = ("en", "pt-BR")

_STRINGS: dict[str, dict[str, str]] = {
    # -- progress ---------------------------------------------------------
    "status.queued": {
        "en": "Queued — position {position} behind an earlier question",
        "pt-BR": "Na fila — posição {position}, atrás de uma pergunta anterior",
    },
    "status.thinking": {"en": "Thinking…", "pt-BR": "Pensando…"},
    "status.working": {"en": "Running {tool}", "pt-BR": "Executando {tool}"},
    "status.answering": {"en": "Writing the answer…", "pt-BR": "Escrevendo a resposta…"},
    "status.waiting": {"en": "Waiting for your answer", "pt-BR": "Aguardando sua resposta"},
    "status.footer": {
        "en": "EpidBot · {elapsed}s · `/epidbot cancel` to stop",
        "pt-BR": "EpidBot · {elapsed}s · `/epidbot cancel` para parar",
    },
    "status.download": {
        "en": "Downloading {done}/{total} files · {mb} MB",
        "pt-BR": "Baixando {done}/{total} arquivos · {mb} MB",
    },
    "status.slow": {
        "en": "Taking longer than usual…",
        "pt-BR": "Demorando mais que o normal…",
    },
    # -- clarification questions -------------------------------------------
    "question.title": {
        "en": "EpidBot has a question",
        "pt-BR": "O EpidBot tem uma pergunta",
    },
    "question.type_answer": {"en": "Type an answer", "pt-BR": "Digitar resposta"},
    "question.use_defaults": {"en": "Use defaults", "pt-BR": "Usar padrões"},
    "question.modal_title": {"en": "Answer EpidBot", "pt-BR": "Responder ao EpidBot"},
    "question.placeholder": {"en": "Your answer…", "pt-BR": "Sua resposta…"},
    "question.only_owner": {
        "en": "Only {owner} can answer this question.",
        "pt-BR": "Apenas {owner} pode responder esta pergunta.",
    },
    "question.answered": {"en": "Answered", "pt-BR": "Respondido"},
    "question.skipped": {
        "en": "No answer — continuing with defaults",
        "pt-BR": "Sem resposta — continuando com os padrões",
    },
    "question.already_answered": {
        "en": "This question was already answered.",
        "pt-BR": "Esta pergunta já foi respondida.",
    },
    "question.empty": {
        "en": "Type an answer, or use one of the buttons.",
        "pt-BR": "Digite uma resposta ou use um dos botões.",
    },
    # -- how a turn ended --------------------------------------------------
    "turn.cancelled": {"en": "Stopped.", "pt-BR": "Interrompido."},
    "turn.interrupted": {
        "en": (
            "Interrupted — another message was sent from your EpidBot account "
            "(for example in the web app), and EpidBot runs one question at a time."
        ),
        "pt-BR": (
            "Interrompido — outra mensagem foi enviada pela sua conta do EpidBot "
            "(por exemplo no site), e o EpidBot processa uma pergunta por vez."
        ),
    },
    "turn.timeout": {
        "en": (
            "EpidBot took longer than {seconds}s, so I stopped waiting. "
            "The analysis may still finish in your EpidBot session."
        ),
        "pt-BR": (
            "O EpidBot demorou mais de {seconds}s, então parei de esperar. "
            "A análise ainda pode terminar na sua sessão do EpidBot."
        ),
    },
    "turn.partial": {"en": "Partial output:", "pt-BR": "Saída parcial:"},
    "turn.not_a_member": {
        "en": (
            "I'm not a member of **{server}** yet, so I can't post there — "
            "answering here. Ask a server admin to add me with the invite "
            "link and I'll reply in the channel."
        ),
        "pt-BR": (
            "Ainda não sou membro de **{server}**, então não posso postar "
            "lá — respondo por aqui. Peça a um administrador para me "
            "adicionar com o link de convite e respondo no canal."
        ),
    },
    "turn.dm_fallback": {
        "en": (
            "I can't post in {channel} (missing permissions there), so I'll answer here instead."
        ),
        "pt-BR": (
            "Não consigo postar em {channel} (faltam permissões lá), então respondo por aqui."
        ),
    },
    "turn.restarted": {
        "en": (
            "The bot restarted while this question was running, so the answer "
            "was lost here. It may still be in your EpidBot session."
        ),
        "pt-BR": (
            "O bot reiniciou enquanto esta pergunta rodava, então a resposta se "
            "perdeu aqui. Ela ainda pode estar na sua sessão do EpidBot."
        ),
    },
    "turn.shutdown": {
        "en": "The bot is stopping, so this question was cancelled. Ask again once it is back.",
        "pt-BR": "O bot está parando, então esta pergunta foi cancelada. Pergunte de novo quando ele voltar.",
    },
    "turn.queued_cancelled": {"en": "Cancelled while queued.", "pt-BR": "Cancelado na fila."},
    # -- errors ------------------------------------------------------------
    "error.auth": {
        "en": "Your EpidBot API key is no longer valid. Use `/epidbot link` to connect again.",
        "pt-BR": "Sua chave de API do EpidBot não é mais válida. Use `/epidbot link` para reconectar.",
    },
    "error.api_access": {
        "en": "API access is not enabled for your EpidBot account. Ask an EpidBot admin to enable it.",
        "pt-BR": "O acesso à API não está ativado na sua conta do EpidBot. Peça a um administrador para ativá-lo.",
    },
    "error.email_unverified": {
        "en": "Verify your e-mail address in EpidBot before using chat.",
        "pt-BR": "Verifique seu e-mail no EpidBot antes de usar o chat.",
    },
    "error.quota": {
        "en": "Your daily token quota is used up. It resets on {reset_date}.",
        "pt-BR": "Sua cota diária de tokens acabou. Ela renova em {reset_date}.",
    },
    "error.rate_limited": {
        "en": "EpidBot is limiting requests right now. Try again in a moment.",
        "pt-BR": "O EpidBot está limitando requisições agora. Tente novamente em instantes.",
    },
    "error.not_found": {
        "en": "That EpidBot session no longer exists. Use `/epidbot new` and ask again.",
        "pt-BR": "Essa sessão do EpidBot não existe mais. Use `/epidbot new` e pergunte de novo.",
    },
    "error.upstream": {
        "en": "EpidBot hit a server error. Try again in a little while.",
        "pt-BR": "O EpidBot teve um erro no servidor. Tente novamente daqui a pouco.",
    },
    "error.transport": {
        "en": "I couldn't reach EpidBot. Check the connection and try again.",
        "pt-BR": "Não consegui falar com o EpidBot. Verifique a conexão e tente de novo.",
    },
    "error.timeout": {
        "en": "EpidBot took too long to answer.",
        "pt-BR": "O EpidBot demorou demais para responder.",
    },
    "error.turn_error": {
        "en": "EpidBot couldn't finish this request.",
        "pt-BR": "O EpidBot não conseguiu concluir esta solicitação.",
    },
    "error.unknown": {
        "en": "Something went wrong while talking to EpidBot.",
        "pt-BR": "Algo deu errado ao falar com o EpidBot.",
    },
    # -- linking -----------------------------------------------------------
    "link.title": {
        "en": "Connect your EpidBot account",
        "pt-BR": "Conectar sua conta do EpidBot",
    },
    "link.key_label": {"en": "EpidBot API key", "pt-BR": "Chave de API do EpidBot"},
    "link.key_placeholder": {
        "en": "ek_… (EpidBot → Settings → API keys)",
        "pt-BR": "ek_… (EpidBot → Configurações → Chaves de API)",
    },
    "link.prompt": {
        "en": (
            "Paste your EpidBot API key. It is stored encrypted and used only "
            "to talk to EpidBot on your behalf."
        ),
        "pt-BR": (
            "Cole sua chave de API do EpidBot. Ela fica armazenada criptografada "
            "e é usada apenas para falar com o EpidBot em seu nome."
        ),
    },
    "link.success": {
        "en": "Connected to EpidBot as **{username}** (plan: {plan}). Key `{hint}`.",
        "pt-BR": "Conectado ao EpidBot como **{username}** (plano: {plan}). Chave `{hint}`.",
    },
    "link.shared_mode": {
        "en": "This bot uses one shared EpidBot account, so there is nothing to connect.",
        "pt-BR": "Este bot usa uma única conta compartilhada do EpidBot, então não há o que conectar.",
    },
    "link.unlinked": {
        "en": "Your EpidBot account was disconnected.",
        "pt-BR": "Sua conta do EpidBot foi desconectada.",
    },
    "link.not_linked_short": {
        "en": "This Discord account isn't connected to EpidBot yet.",
        "pt-BR": "Esta conta do Discord ainda não está conectada ao EpidBot.",
    },
    "link.bad_key": {
        "en": "That key wasn't accepted by EpidBot (`{reason}`). Check it and try again.",
        "pt-BR": "Essa chave não foi aceita pelo EpidBot (`{reason}`). Confira e tente de novo.",
    },
    # -- conversation ------------------------------------------------------
    "not_linked": {
        "en": (
            "{mention} This conversation isn't connected to EpidBot yet. "
            "Use `/epidbot link` to connect your account."
        ),
        "pt-BR": (
            "{mention} Esta conversa ainda não está conectada ao EpidBot. "
            "Use `/epidbot link` para conectar sua conta."
        ),
    },
    "guild.not_allowed": {
        "en": "This server isn't allowed to use this bot.",
        "pt-BR": "Este servidor não está autorizado a usar este bot.",
    },
    "user.slow_down": {
        "en": "Give me a moment before asking again.",
        "pt-BR": "Me dê um instante antes de perguntar de novo.",
    },
    "user.not_owner": {
        "en": "This conversation belongs to {owner}. Use `/epidbot ask` to start your own.",
        "pt-BR": "Esta conversa pertence a {owner}. Use `/epidbot ask` para iniciar a sua.",
    },
    "cmd.ask.modal_title": {"en": "Ask EpidBot", "pt-BR": "Perguntar ao EpidBot"},
    "cmd.ask.modal_label": {"en": "Your question", "pt-BR": "Sua pergunta"},
    "cmd.ask.modal_placeholder": {
        "en": "What would you like to know or analyse?",
        "pt-BR": "O que você gostaria de saber ou analisar?",
    },
    "ask.echo_title": {
        "en": "{mention} asked EpidBot",
        "pt-BR": "{mention} perguntou ao EpidBot",
    },
    "ask.ack": {"en": "On it — answering here.", "pt-BR": "Já estou cuidando — respondo aqui."},
    "ask.ack_thread": {
        "en": "On it — answering in {thread}.",
        "pt-BR": "Já estou cuidando — respondo em {thread}.",
    },
    "ask.no_content": {
        "en": "Add a question after the mention — or attach an image.",
        "pt-BR": "Escreva uma pergunta depois da menção — ou anexe uma imagem.",
    },
    "ask.attachments_skipped": {
        "en": "Skipped {count} attachment(s): only images up to 10 MB are accepted.",
        "pt-BR": "{count} anexo(s) ignorado(s): só imagens de até 10 MB são aceitas.",
    },
    "ask.attachments_unsupported": {
        "en": (
            "Skipped {count} attachment(s): the current transport (rest) can't "
            "carry images. Switch to ws to attach them."
        ),
        "pt-BR": (
            "{count} anexo(s) ignorado(s): o transporte atual (rest) não pode "
            "carregar imagens. Volte para ws para anexá-las."
        ),
    },
    # -- commands ----------------------------------------------------------
    "cmd.new.done": {
        "en": "Started a new EpidBot session. Your next message starts fresh.",
        "pt-BR": "Nova sessão do EpidBot iniciada. Sua próxima mensagem começa do zero.",
    },
    "cmd.new.none": {
        "en": "There's no EpidBot session in this conversation yet.",
        "pt-BR": "Ainda não há uma sessão do EpidBot nesta conversa.",
    },
    "cmd.cancel.running": {"en": "Stopping your question…", "pt-BR": "Parando sua pergunta…"},
    "cmd.cancel.queued": {
        "en": "Cancelled your queued question.",
        "pt-BR": "Sua pergunta na fila foi cancelada.",
    },
    "cmd.cancel.nothing": {
        "en": "There's nothing to cancel.",
        "pt-BR": "Não há nada para cancelar.",
    },
    "cmd.status.title": {"en": "EpidBot status", "pt-BR": "Status do EpidBot"},
    "cmd.status.quota_value": {
        "en": "{used} / {limit} tokens · resets {date}",
        "pt-BR": "{used} / {limit} tokens · renova em {date}",
    },
    "cmd.status.account": {"en": "Account", "pt-BR": "Conta"},
    "cmd.status.key": {"en": "Key", "pt-BR": "Chave"},
    "cmd.status.session": {"en": "Session", "pt-BR": "Sessão"},
    "cmd.status.quota": {"en": "Quota", "pt-BR": "Cota"},
    "cmd.status.queue": {"en": "Queue", "pt-BR": "Fila"},
    "cmd.status.locale": {"en": "Answers in", "pt-BR": "Respostas em"},
    "cmd.status.idle": {"en": "idle", "pt-BR": "ocioso"},
    "cmd.status.active": {"en": "running", "pt-BR": "em execução"},
    "cmd.status.none": {"en": "none", "pt-BR": "nenhuma"},
    "cmd.locale.done": {
        "en": "EpidBot will answer in **{language}** from now on.",
        "pt-BR": "O EpidBot vai responder em **{language}** a partir de agora.",
    },
    "cmd.help.text": {
        "en": (
            "**Talking to EpidBot**\n"
            "• DM me, or `/epidbot ask` — every message in that conversation keeps its context.\n"
            "• In a server, **@mention** me or **reply** to one of my messages: I open a thread per question.\n"
            "• Attach images (PNG/JPEG/WebP/GIF) for EpidBot to look at.\n"
            "**Commands**\n"
            "• `/epidbot ask` — ask a question (add `ephemeral` to keep the answer private)\n"
            "• `/epidbot new` — start a fresh conversation\n"
            "• `/epidbot cancel` — stop the current question\n"
            "• `/epidbot status` — account, session and quota\n"
            "• `/epidbot locale` — language EpidBot answers in\n"
            "• `/epidbot history` — the conversation so far, as a file\n"
            "• `/epidbot link` / `/epidbot unlink` — connect or disconnect your EpidBot account\n"
            "\n"
            "EpidBot runs **one question at a time** per account; extra questions wait in a queue."
        ),
        "pt-BR": (
            "**Conversando com o EpidBot**\n"
            "• Me chame no privado, ou use `/epidbot ask` — cada mensagem nessa conversa mantém o contexto.\n"
            "• Em um servidor, **mencione**-me ou **responda** a uma das minhas mensagens: eu abro uma thread por pergunta.\n"
            "• Anexe imagens (PNG/JPEG/WebP/GIF) para o EpidBot analisar.\n"
            "**Comandos**\n"
            "• `/epidbot ask` — faça uma pergunta (use `ephemeral` para manter a resposta privada)\n"
            "• `/epidbot new` — comece uma conversa nova\n"
            "• `/epidbot cancel` — pare a pergunta atual\n"
            "• `/epidbot status` — conta, sessão e cota\n"
            "• `/epidbot locale` — idioma das respostas do EpidBot\n"
            "• `/epidbot history` — a conversa até aqui, em arquivo\n"
            "• `/epidbot link` / `/epidbot unlink` — conecte ou desconecte sua conta do EpidBot\n"
            "\n"
            "O EpidBot processa **uma pergunta por vez** por conta; as outras ficam em uma fila."
        ),
    },
    # -- answer and history ------------------------------------------------
    "answer.open": {"en": "Open in EpidBot", "pt-BR": "Abrir no EpidBot"},
    "answer.tokens": {"en": "{total} tokens", "pt-BR": "{total} tokens"},
    "answer.more_attached": {
        "en": "… ({count} more parts attached as a file)",
        "pt-BR": "… (mais {count} partes anexadas em um arquivo)",
    },
    "answer.plot_alt": {"en": "Plot {n}", "pt-BR": "Gráfico {n}"},
    "history.title": {
        "en": "EpidBot conversation transcript",
        "pt-BR": "Transcrição da conversa no EpidBot",
    },
    "history.empty": {
        "en": "No messages in this session yet.",
        "pt-BR": "Ainda não há mensagens nesta sessão.",
    },
    # -- events ------------------------------------------------------------
    "event.joined": {
        "en": (
            "Thanks for adding me! I bring **EpidBot** — an AI agent for public-health "
            "data analysis — into Discord.\n"
            "1. Connect your account: send me `/epidbot link` **in a direct message**.\n"
            "2. Ask away: DM me, or **@mention** me in a channel (I open a thread per question).\n"
            "Try `/epidbot help` for the full list."
        ),
        "pt-BR": (
            "Obrigado por me adicionar! Eu trago o **EpidBot** — um agente de IA para análise "
            "de dados de saúde pública — para o Discord.\n"
            "1. Conecte sua conta: envie `/epidbot link` **em uma mensagem direta**.\n"
            "2. Pergunte à vontade: me chame no privado ou **mencione**-me em um canal (eu abro uma thread por pergunta).\n"
            "Use `/epidbot help` para ver a lista completa."
        ),
    },
    "event.command_failed": {
        "en": "That command didn't work. Please try again.",
        "pt-BR": "Esse comando não funcionou. Tente novamente.",
    },
}


def ui_locale(discord_locale: str | None) -> str:
    """Pick the catalog language for a Discord locale such as ``pt-BR``."""
    return "pt-BR" if (discord_locale or "").lower().startswith("pt") else "en"


def epidbot_locale(discord_locale: str | None, default: str = "en") -> str:
    """Map a Discord locale to one of the locales EpidBot answers in."""
    lang = (discord_locale or "").lower()
    if lang.startswith("pt"):
        return "pt-BR"
    if lang.startswith("es"):
        return "es"
    if lang.startswith("ar"):
        return "ar"
    if lang.startswith("zh"):
        return "zh-CN"
    if lang.startswith("en"):
        return "en"
    return default


def tr(locale: str | None, key: str, **kwargs: Any) -> str:
    """Look up a message in the catalog, formatting ``{placeholders}``."""
    language = ui_locale(locale)
    template = _STRINGS[key][language]
    return template.format(**kwargs)


__all__ = ["UI_LOCALES", "epidbot_locale", "tr", "ui_locale"]
