"""
ui/prompts.py
=============
Reusable, validated Rich prompts used by the interactive wizards.
"""

from __future__ import annotations

from rich.console import Console
from rich.prompt import Confirm, IntPrompt, Prompt

console = Console()

RESOLUTIONS = {
    "1": ("360p", "640x360"),
    "2": ("480p", "854x480"),
    "3": ("720p", "1280x720"),
    "4": ("1080p", "1920x1080"),
    "5": ("Auto (source resolution)", ""),
}


def ask_text(label: str, default: str = "", required: bool = True) -> str:
    while True:
        value = Prompt.ask(f"[bold cyan]{label}[/]", default=default or None)
        value = (value or "").strip()
        if value or not required:
            return value
        console.print("[red]This field is required.[/]")


def ask_int(label: str, default: int, min_value: int | None = None, max_value: int | None = None) -> int:
    while True:
        value = IntPrompt.ask(f"[bold cyan]{label}[/]", default=default)
        if min_value is not None and value < min_value:
            console.print(f"[red]Must be at least {min_value}.[/]")
            continue
        if max_value is not None and value > max_value:
            console.print(f"[red]Must be at most {max_value}.[/]")
            continue
        return value


def ask_yes_no(label: str, default: bool = True) -> bool:
    return Confirm.ask(f"[bold cyan]{label}[/]", default=default)


def ask_resolution_choice() -> str:
    console.print("\n[bold]Resolution:[/]")
    for key, (label, _) in RESOLUTIONS.items():
        console.print(f"  [{key}] {label}")
    choice = Prompt.ask("Select", choices=list(RESOLUTIONS.keys()), default="3")
    return RESOLUTIONS[choice][1] or "1280x720"


def ask_menu_choice(label: str, valid_choices: list[str]) -> str:
    return Prompt.ask(f"[bold cyan]{label}[/]", choices=valid_choices, show_choices=False)


def pause(message: str = "Press Enter to continue...") -> None:
    console.input(f"\n[dim]{message}[/]")
