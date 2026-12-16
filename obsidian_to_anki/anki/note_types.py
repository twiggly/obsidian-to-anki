from __future__ import annotations

from ..models import AnkiNoteTypeInstallResult
from .configuration import ConfigurationPlan, ConfigurationStep, apply_configuration
from .connect_client import (
    AnkiConnectError,
    invoke_anki_connect,
    unexpected_anki_response_message,
    validate_anki_names,
)
from .managed_notes import AnkiTransport

OBSIDIAN_DEFINITIONS_NOTE_TYPE_NAME = "Term & Definition (Obsidian)"
OBSIDIAN_DEFINITIONS_MIN_VERSION = 6
OBSIDIAN_DEFINITIONS_FIELD_NAMES = ("Front", "Back")
OBSIDIAN_DEFINITIONS_CARD_TEMPLATES = (
    {
        "Name": "Word to Definition",
        "Front": '<div class="front">{{Front}}</div>',
        "Back": '<div class="front">{{Front}}</div>\n\n<hr id="answer">\n\n<div class="back">\n  {{Back}}\n</div>',
    },
    {
        "Name": "Definition to Word",
        "Front": '<div class="back reverse-definition">\n  {{Back}}\n</div>',
        "Back": '<div class="back reverse-definition">\n  {{Back}}\n</div>\n\n<hr id="answer">\n\n<div class="front">{{Front}}</div>',
    },
)
OBSIDIAN_DEFINITIONS_STYLING = """.card {
  font-family: Arial, sans-serif;
  font-size: 22px;
  color: #f2f2f2;
  background: #2f2f2f;
  text-align: center;
  padding: 28px 20px;
}

.front {
  font-size: 1.35em;
  font-weight: bold;
}

.back {
  text-align: left;
  max-width: 720px;
  margin: 0 auto;
  line-height: 1.35;
}

.reverse-definition {
  text-align: left;
  max-width: 720px;
  margin: 0 auto;
  line-height: 1.35;
}

/* Only style top-level content blocks */
.back > div {
  margin: 0 0 0.45em 0;
}

.back .dictionary-entry {
  margin: 0 0 0.9em 0;
  padding: 0.1em 0 0.15em 0.8em;
  border-left: 3px solid #b8b1a6;
}

.back .pos {
  margin: 0 0 0.2em 0;
  font-size: 0.68em;
  font-weight: 700;
  letter-spacing: 0.08em;
  text-transform: uppercase;
  color: #d8c792;
}

.back .gloss {
  margin: 0 0 0.28em 0;
}

.back ul {
  margin: 0.2em 0 0.55em 1.2em;
  padding-left: 0.4em;
}

.back .dictionary-entry ul {
  margin-top: 0.15em;
  margin-bottom: 0.35em;
}

.back li {
  margin: 0.12em 0;
}

#answer {
  border: none;
  border-top: 1px solid #b8b1a6;
  margin: 18px auto 20px;
  max-width: 720px;
}
"""


def _validate_template_mapping(value: object, action: str) -> dict[str, dict[str, str]]:
    if not isinstance(value, dict):
        raise AnkiConnectError(unexpected_anki_response_message(action))
    normalized: dict[str, dict[str, str]] = {}
    for template_name, template in value.items():
        if not isinstance(template_name, str) or not isinstance(template, dict):
            raise AnkiConnectError(unexpected_anki_response_message(action))
        front = template.get("Front")
        back = template.get("Back")
        if not isinstance(front, str) or not isinstance(back, str):
            raise AnkiConnectError(unexpected_anki_response_message(action))
        normalized[template_name] = {"Front": front, "Back": back}
    return normalized


def _template_details(template: dict[str, str]) -> str:
    return f"Front\n{template['Front']}\nBack\n{template['Back']}"


def read_note_type_plan(
    url: str, invoke: AnkiTransport
) -> ConfigurationPlan[AnkiNoteTypeInstallResult]:
    name = OBSIDIAN_DEFINITIONS_NOTE_TYPE_NAME
    version = invoke(url, "version", None)
    if not isinstance(version, int) or version < OBSIDIAN_DEFINITIONS_MIN_VERSION:
        raise AnkiConnectError(
            f"Installing the {name} note type requires AnkiConnect 6 or newer. Update the add-on and try again."
        )

    if name not in validate_anki_names(invoke(url, "modelNames", None), "modelNames"):
        descriptions = [
            f"Add template ‘{template['Name']}’\n{_template_details(template)}"
            for template in OBSIDIAN_DEFINITIONS_CARD_TEMPLATES
        ]
        step = ConfigurationStep(
            "createModel",
            {
                "modelName": name,
                "inOrderFields": list(OBSIDIAN_DEFINITIONS_FIELD_NAMES),
                "css": OBSIDIAN_DEFINITIONS_STYLING,
                "isCloze": False,
                "cardTemplates": [dict(t) for t in OBSIDIAN_DEFINITIONS_CARD_TEMPLATES],
            },
            "\n\n".join(
                [
                    "Create the note type with Front and Back fields.",
                    *descriptions,
                    f"Add CSS\n{OBSIDIAN_DEFINITIONS_STYLING}",
                ]
            ),
            f"Created note type ‘{name}’.",
        )
        return ConfigurationPlan(
            f"Note type ‘{name}’", None, (step,), AnkiNoteTypeInstallResult(name, created=True)
        )

    params = {"modelName": name}
    fields = validate_anki_names(invoke(url, "modelFieldNames", params), "modelFieldNames")
    if not all(field in fields for field in OBSIDIAN_DEFINITIONS_FIELD_NAMES):
        raise AnkiConnectError(
            f"The existing Anki note type '{name}' doesn't use the required Front and Back fields. Rename or remove it in Anki, then try the installer again."
        )

    templates = _validate_template_mapping(invoke(url, "modelTemplates", params), "modelTemplates")
    styling = invoke(url, "modelStyling", params)
    if not isinstance(styling, dict) or not isinstance(styling.get("css"), str):
        raise AnkiConnectError(unexpected_anki_response_message("modelStyling"))
    css = styling["css"]

    steps = []
    updates = {}
    descriptions = []
    for template in OBSIDIAN_DEFINITIONS_CARD_TEMPLATES:
        title = template["Name"]
        current = templates.get(title)
        desired = {"Front": template["Front"], "Back": template["Back"]}
        if current is None:
            steps.append(
                ConfigurationStep(
                    "modelTemplateAdd",
                    {"modelName": name, "template": dict(template)},
                    f"Add template ‘{title}’\n{_template_details(template)}",
                    f"Added template ‘{title}’.",
                )
            )
        elif current != desired:
            updates[title] = desired
            descriptions.append(
                f"Replace template ‘{title}’\nCurrent\n{_template_details(current)}\n"
                f"Proposed\n{_template_details(desired)}"
            )

    if updates:
        steps.append(
            ConfigurationStep(
                "updateModelTemplates",
                {"model": {"name": name, "templates": updates}},
                "\n\n".join(descriptions),
                f"Updated templates {', '.join(updates)}.",
            )
        )
    if css != OBSIDIAN_DEFINITIONS_STYLING:
        steps.append(
            ConfigurationStep(
                "updateModelStyling",
                {"model": {"name": name, "css": OBSIDIAN_DEFINITIONS_STYLING}},
                f"Replace CSS\nCurrent CSS\n{css}\nProposed CSS\n{OBSIDIAN_DEFINITIONS_STYLING}",
                f"Updated CSS for ‘{name}’.",
            )
        )
    return ConfigurationPlan(
        f"Note type ‘{name}’ (affects every note using it)",
        (tuple(fields), templates, css),
        tuple(steps),
        AnkiNoteTypeInstallResult(name, created=False, changed=bool(steps)),
    )


def install_obsidian_definitions_note_type(
    anki_connect_url: str,
    *,
    invoke_anki_connect_fn: AnkiTransport = invoke_anki_connect,
    approved_plan: ConfigurationPlan[AnkiNoteTypeInstallResult] | None = None,
) -> AnkiNoteTypeInstallResult:
    return apply_configuration(
        anki_connect_url, invoke_anki_connect_fn, read_note_type_plan, approved_plan
    )
