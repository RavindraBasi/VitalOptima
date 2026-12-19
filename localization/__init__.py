"""VitalOptima Multilingual Localization Package (R5.1)."""
from localization.translations import LANGUAGE_LABELS, SUPPORTED_LANGUAGES, TRANSLATIONS
from localization.translator import (
    DEFAULT_LANGUAGE,
    get_current_language,
    get_translation_completeness_report,
    set_current_language,
    t,
    translate_value,
)

__all__ = [
    "DEFAULT_LANGUAGE",
    "LANGUAGE_LABELS",
    "SUPPORTED_LANGUAGES",
    "TRANSLATIONS",
    "get_current_language",
    "get_translation_completeness_report",
    "set_current_language",
    "t",
    "translate_value",
]
