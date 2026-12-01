from __future__ import annotations

import re
from typing import Any, NamedTuple


class DocumentCopy(NamedTuple):
    ready: str
    not_ready: str
    no_questions: str
    legacy_labels: tuple[str, ...] = ()


_DOCUMENT_COPY = {
    "en": DocumentCopy(
        "The brief is ready to start work.",
        "The brief is not ready to start work.",
        "No clarifying questions were generated for this brief.",
    ),
    "ru": DocumentCopy(
        "Бриф готов к началу работы.",
        "Бриф пока не готов к началу работы.",
        "Уточняющих вопросов по брифу нет.",
        ("результаты", "срок", "бюджет", "ограничения"),
    ),
    "es": DocumentCopy(
        "La solicitud está lista para empezar.",
        "La solicitud aún no está lista para empezar.",
        "No se generaron preguntas aclaratorias para esta solicitud.",
        ("entregables", "plazo", "presupuesto", "restricciones"),
    ),
    "de": DocumentCopy(
        "Das Briefing ist bereit für den Arbeitsbeginn.",
        "Das Briefing ist noch nicht bereit für den Arbeitsbeginn.",
        "Für dieses Briefing wurden keine Rückfragen erstellt.",
        ("liefergegenstände", "frist", "einschränkungen"),
    ),
    "fr": DocumentCopy(
        "Le brief est prêt pour le démarrage du travail.",
        "Le brief n’est pas encore prêt pour le démarrage du travail.",
        "Aucune question de clarification n’a été générée pour ce brief.",
        ("livrables", "échéance", "contraintes"),
    ),
    "it": DocumentCopy(
        "Il brief è pronto per iniziare il lavoro.",
        "Il brief non è ancora pronto per iniziare il lavoro.",
        "Non sono state generate domande di chiarimento per questo brief.",
        ("consegne", "scadenza", "vincoli"),
    ),
    "pt": DocumentCopy(
        "O briefing está pronto para iniciar o trabalho.",
        "O briefing ainda não está pronto para iniciar o trabalho.",
        "Não foram geradas perguntas de esclarecimento para este briefing.",
        ("entregáveis", "prazo", "orçamento", "restrições"),
    ),
}


def _document_copy(summary: str, sections: list[dict[str, Any]]) -> DocumentCopy:
    tag = re.fullmatch(r"([a-z]{2})(?:-[a-z0-9]{2,8})*", summary.strip().lower())
    if tag:
        return _DOCUMENT_COPY.get(tag[1], _DOCUMENT_COPY["en"])
    for copy in _DOCUMENT_COPY.values():
        if summary in (copy.ready, copy.not_ready):
            return copy

    # Legacy documents have no language tag. Localized labels and known prose identify common cases.
    if re.match(r"[А-Яа-яЁё]", summary.lstrip()):
        return _DOCUMENT_COPY["ru"]
    if summary.casefold().startswith(("el encargo ", "la solicitud ", "el brief ")):
        return _DOCUMENT_COPY["es"]
    details = next((s["content"] for s in sections if s.get("id") == "key-details"), "")
    labels = {
        line.partition(":")[0].strip().casefold() for line in details.splitlines() if ":" in line
    }
    return next(
        (copy for copy in _DOCUMENT_COPY.values() if labels.intersection(copy.legacy_labels)),
        _DOCUMENT_COPY["en"],
    )


def project_brief_decoder_result(output: dict[str, Any]) -> dict[str, Any]:
    document = output["document"]
    sections = document["sections"]
    questions = output["questions"]
    copy = _document_copy(document["summary"], sections)
    ready = not (output["issues"] or output["brief"]["missing_fields"] or questions)
    next_steps = "\n".join(f"- {question['question']}" for question in questions)
    return {
        **output,
        "document": {
            **document,
            "summary": copy.ready if ready else copy.not_ready,
            "sections": [
                {**section, "content": next_steps or copy.no_questions}
                if section["id"] == "next-steps"
                else section
                for section in sections
            ],
        },
    }
