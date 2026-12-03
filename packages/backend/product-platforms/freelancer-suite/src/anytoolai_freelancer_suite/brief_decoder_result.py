from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any, NamedTuple


class DocumentCopy(NamedTuple):
    ready: str
    not_ready: str
    no_questions: str
    labels: tuple[str, str, str, str, str, str]
    no_overview: str
    no_details: str
    no_gaps: str
    confirm: str


_FIELDS = ("project_goal", "target_audience", "deliverables", "deadline", "budget", "constraints")
_DOCUMENT_COPY = {
    "en": DocumentCopy(
        "The brief is ready to start work.",
        "The brief is not ready to start work.",
        "No clarifying questions were generated for this brief.",
        ("Project goal", "Target audience", "Deliverables", "Deadline", "Budget", "Constraints"),
        "The brief does not state what the client wants.",
        "No deliverables, deadline, budget or constraints were found in the brief.",
        "No issues were found in the brief, and nothing requested is missing.",
        "Confirm with the client",
    ),
    "ru": DocumentCopy(
        "Бриф готов к началу работы.",
        "Бриф пока не готов к началу работы.",
        "Уточняющих вопросов по брифу нет.",
        ("Цель проекта", "Целевая аудитория", "Результаты", "Срок", "Бюджет", "Ограничения"),
        "В брифе не указано, чего хочет заказчик.",
        "Результаты, срок, бюджет и ограничения не указаны.",
        "Бриф полон, все необходимые сведения указаны.",
        "Уточнить у заказчика",
    ),
    "es": DocumentCopy(
        "La solicitud está lista para empezar.",
        "La solicitud aún no está lista para empezar.",
        "No se generaron preguntas aclaratorias para esta solicitud.",
        (
            "Objetivo del proyecto", "Público objetivo", "Entregables", "Plazo",
            "Presupuesto", "Restricciones",
        ),
        "La solicitud no indica qué quiere el cliente.",
        "No se indican entregables concretos, plazo, presupuesto ni restricciones.",
        "La solicitud está completa y contiene toda la información necesaria.",
        "Confirmar con el cliente",
    ),
    "de": DocumentCopy(
        "Das Briefing ist bereit für den Arbeitsbeginn.",
        "Das Briefing ist noch nicht bereit für den Arbeitsbeginn.",
        "Für dieses Briefing wurden keine Rückfragen erstellt.",
        ("Projektziel", "Zielgruppe", "Ergebnisse", "Frist", "Budget", "Einschränkungen"),
        "Das Briefing nennt kein Projektziel.",
        "Ergebnisse, Frist, Budget und Einschränkungen sind nicht angegeben.",
        "Das Briefing ist vollständig und enthält alle erforderlichen Angaben.",
        "Mit dem Auftraggeber klären",
    ),
    "fr": DocumentCopy(
        "Le brief est prêt pour le démarrage du travail.",
        "Le brief n’est pas encore prêt pour le démarrage du travail.",
        "Aucune question de clarification n’a été générée pour ce brief.",
        ("Objectif du projet", "Public cible", "Livrables", "Échéance", "Budget", "Contraintes"),
        "Le brief ne précise pas ce que souhaite le client.",
        "Les livrables, l’échéance, le budget et les contraintes ne sont pas précisés.",
        "Le brief est complet et contient toutes les informations nécessaires.",
        "À confirmer avec le client",
    ),
    "it": DocumentCopy(
        "Il brief è pronto per iniziare il lavoro.",
        "Il brief non è ancora pronto per iniziare il lavoro.",
        "Non sono state generate domande di chiarimento per questo brief.",
        (
            "Obiettivo del progetto", "Pubblico di riferimento", "Consegne", "Scadenza",
            "Budget", "Vincoli",
        ),
        "Il brief non indica cosa desidera il cliente.",
        "Le consegne, la scadenza, il budget e i vincoli non sono indicati.",
        "Il brief è completo e contiene tutte le informazioni necessarie.",
        "Da confermare con il cliente",
    ),
    "pt": DocumentCopy(
        "O briefing está pronto para iniciar o trabalho.",
        "O briefing ainda não está pronto para iniciar o trabalho.",
        "Não foram geradas perguntas de esclarecimento para este briefing.",
        ("Objetivo do projeto", "Público-alvo", "Entregáveis", "Prazo", "Orçamento", "Restrições"),
        "O briefing não indica o que o cliente pretende.",
        "Os entregáveis, o prazo, o orçamento e as restrições não foram indicados.",
        "O briefing está completo e contém todas as informações necessárias.",
        "Confirmar com o cliente",
    ),
}


def _bullets(items: list[str]) -> str:
    return "\n".join(f"- {item}" for item in items)


def _details(value: str | list[str], label: str) -> str:
    if isinstance(value, list):
        return f"{label}:\n{_bullets(value)}"
    return f"{label}: {value}"


def project_brief_decoder_result(
    output: dict[str, Any], presentation: Mapping[str, Any]
) -> tuple[dict[str, Any], dict[str, Any]]:
    brief = output["brief"]
    values = dict(brief["values"])
    issues = output["issues"]
    questions = output["questions"]
    # A01 validates the tag as a requested field. Keep it separate from project facts on the wire.
    language = values.pop("analysis_language", presentation.get("analysis_language"))
    if not isinstance(language, str) or not re.fullmatch(
        r"[A-Za-z]{2,3}(-[A-Za-z0-9]{2,8})*", language
    ):
        language = None
    canonical_brief = {**brief, "values": values}
    if "confidence" in brief:
        canonical_brief["confidence"] = {
            field: score for field, score in brief["confidence"].items()
            if field != "analysis_language"
        }

    # Store readable text for clients that predate localized presentation metadata.
    copy = _DOCUMENT_COPY.get((language or "").split("-", 1)[0].lower(), _DOCUMENT_COPY["en"])
    labels = dict(zip(_FIELDS, copy.labels, strict=True))
    overview = "\n".join(
        text for text in (
            values.get("project_goal"),
            _details(values["target_audience"], labels["target_audience"])
            if "target_audience" in values else None,
        ) if text is not None
    )
    details = "\n".join(
        _details(values[field], labels[field]) for field in _FIELDS[2:] if field in values
    )
    missing = brief["missing_fields"]
    gaps = [f"- {issue['description']}" for issue in issues]
    if missing:
        gaps.append(f"{copy.confirm}: {', '.join(labels[field].lower() for field in missing)}.")
    next_steps = _bullets([question["question"] for question in questions])
    ready = not (issues or missing or questions)
    return {
        **output,
        "brief": canonical_brief,
        "document": {
            "summary": copy.ready if ready else copy.not_ready,
            "sections": [
                {
                    "id": "overview",
                    "title": "Project overview",
                    "content": overview or copy.no_overview,
                },
                {
                    "id": "key-details",
                    "title": "Key details",
                    "content": details or copy.no_details,
                    "metadata": {"kind": "list"},
                },
                {
                    "id": "gaps",
                    "title": "Gaps and risks",
                    "content": "\n".join(gaps) or copy.no_gaps,
                },
                {
                    "id": "next-steps",
                    "title": "Questions to ask",
                    "content": next_steps or copy.no_questions,
                    "metadata": {"kind": "list"},
                },
            ],
        },
    }, {"analysis_language": language, "ready": ready}
