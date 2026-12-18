"""Brazilian Portuguese for the slash-command names and descriptions.

discord.py localizes commands through a ``Translator`` installed on the
command tree: every name and description written with :func:`L` is offered
to it for each locale. English is the source text; ``PT_BR`` holds the
Brazilian Portuguese forms (a test checks every source text is covered).
"""

import discord
from discord import app_commands

PT_BR: dict[str, str] = {
    "epidbot": "epidbot",
    "Talk to EpidBot, an AI agent for public-health data": (
        "Converse com o EpidBot, um agente de IA para dados de saúde pública"
    ),
    "ask": "perguntar",
    "Ask EpidBot a question": "Faça uma pergunta ao EpidBot",
    "Your question; leave empty to type a longer one": (
        "Sua pergunta; deixe vazio para digitar uma mais longa"
    ),
    "Show the answer only to you": "Mostrar a resposta só para você",
    "new": "novo",
    "Start a fresh EpidBot conversation here": "Comece uma nova conversa com o EpidBot aqui",
    "cancel": "cancelar",
    "Stop EpidBot's current answer here": "Pare a resposta atual do EpidBot aqui",
    "status": "status",
    "Your EpidBot account, session and quota": "Sua conta, sessão e cota do EpidBot",
    "locale": "idioma",
    "Language EpidBot answers you in": "Idioma das respostas do EpidBot",
    "Language to answer in": "Idioma das respostas",
    "history": "historico",
    "This conversation in EpidBot, as a file": "Esta conversa no EpidBot, em arquivo",
    "link": "conectar",
    "Connect your EpidBot account": "Conecte sua conta do EpidBot",
    "unlink": "desconectar",
    "Disconnect your EpidBot account": "Desconecte sua conta do EpidBot",
    "help": "ajuda",
    "How to talk to EpidBot here": "Como falar com o EpidBot aqui",
}


def L(text: str) -> app_commands.locale_str:
    """A translatable command name or description, written in English."""
    return app_commands.locale_str(text)


class PtBrTranslator(app_commands.Translator):
    """Applies :data:`PT_BR` to the command tree for pt-BR users."""

    async def translate(
        self,
        string: app_commands.locale_str | str,
        locale: discord.Locale,
        context: app_commands.TranslationContext,
    ) -> str | None:
        if locale is not discord.Locale.brazil_portuguese:
            return None
        return PT_BR.get(getattr(string, "message", string))


__all__ = ["PT_BR", "L", "PtBrTranslator"]
