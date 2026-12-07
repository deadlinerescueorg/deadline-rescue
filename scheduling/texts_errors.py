"""English and Spanish details for the scheduling API's errors and notices.

Raised as ``scheduling.language.LocalizedHTTPException`` so the English ``detail`` is
the original message and the app's handler re-renders it in the request's
language. ``invalid_approval`` is not an error but the reason shown on an
approved plan that no longer fits. Both languages of a key use the same
``{fields}``.

Errors that pass a lower-level exception's own text through (a plan-store
``LookupError`` or ``ValueError``, a request the adapter refuses) are not in
this catalog and stay in English.
"""

from typing import Final

from .language import Catalog

_EN: Final[dict[str, str]] = {
    "version_unreadable": (
        "This plan version can no longer be read, for example because its "
        "time zone is no longer supported. Generate a new draft."
    ),
    "version_unavailable": (
        "The requested plan version is unavailable. Only the newest "
        "{count} unapproved drafts are kept; generate a new draft."
    ),
    "inputs_changed": "Workspace inputs changed. Generate a new draft.",
    "move_source_unavailable": (
        "This session has started or is unavailable. "
        "Replan to move your remaining work."
    ),
    "pins_changed": ("Pins changed. Replan or unpin the sessions before approval."),
    "pin_conflict": "Some pinned times no longer fit. Review your pinned sessions.",
    "stale_link": "Your plan inputs changed. Preview the step link again.",
    "link_cycle": ("That order would create a loop between assignment steps."),
    "link_limit": ("This assignment already has the maximum number of earlier steps."),
    "move_same_time": "Choose a different start time.",
    "slot_unavailable": "That slot is no longer available. Find new times.",
    "recovery_unavailable": "Choose a missed session from your latest approved plan.",
    "reimport": (
        "Reimport these calendars for the selected date and time zone: {sources}"
    ),
    "stale_limits": "Your limits changed in another tab. Here are the latest.",
    "stale_rest": "Your rest settings changed in another tab. Here are the latest.",
    "preview_busy": "Still working out your last preview. Give it a moment.",
    "preview_expired": "This preview is out of date. Try your change again.",
    "task_not_found": "Assignment not found.",
    "send_change": "Send a change to preview.",
    "draft_started": "The draft has already started. Generate a new draft.",
    "approve_to_check_in": "Approve this plan before checking in on it.",
    "bad_session_start": "That session start is not a valid time.",
    "session_not_in_plan": "That session is not part of this plan.",
    "session_not_started": "That session has not started yet.",
    "partial_minutes": "Choose 1 to {length} minutes for a partial session.",
    "minutes_partly_only": "Minutes only apply to a partly done session.",
    "timed_minutes_done_only": "Timed minutes only apply to work you did.",
    "invalid_approval": (
        "This approved plan no longer fits. Replan to fit your details."
    ),
    "approve_to_download": "Approve this plan version before downloading.",
    "download_latest": "Download the latest approved version.",
    "csrf": (
        "This request did not come from the Deadline Rescue page. "
        "Reload the page and try again."
    ),
    "feed_too_many": "You have made several calendar links in a row. Try again later.",
    "reminder_choice": "Choose Off or one of {choices} minutes.",
    "stale_reminder": "Your reminder changed in another tab. Here is the latest.",
    "bad_timezone": "That time zone is not recognised.",
    "delete_failed": (
        "Some of your data could not be deleted. Retry to finish deleting it."
    ),
}

_ES: Final[dict[str, str]] = {
    "version_unreadable": (
        "Ya no se puede leer esta versión del plan, por ejemplo porque su zona "
        "horaria dejó de ser compatible. Genera un borrador nuevo."
    ),
    "version_unavailable": (
        "Esa versión del plan ya no está disponible. Solo se guardan los "
        "{count} borradores sin aprobar más recientes; genera uno nuevo."
    ),
    "inputs_changed": "Tus datos cambiaron desde este borrador. Genera uno nuevo.",
    "move_source_unavailable": (
        "Esta sesión ya empezó o no está disponible. Vuelve a planificar para "
        "mover el trabajo pendiente."
    ),
    "pins_changed": (
        "Las sesiones fijadas cambiaron. Vuelve a planificar o quita las fijaciones "
        "antes de aprobar."
    ),
    "pin_conflict": "Algunos horarios fijados ya no encajan. Revisa esas sesiones.",
    "stale_link": "Tu plan cambió. Vuelve a previsualizar el orden de los pasos.",
    "link_cycle": ("Ese orden crearía un ciclo entre los pasos."),
    "link_limit": ("Esta tarea ya tiene el máximo de pasos anteriores."),
    "move_same_time": "Elige otra hora de inicio.",
    "slot_unavailable": "Ese horario ya no está disponible. Busca otros horarios.",
    "recovery_unavailable": "Elige una sesión perdida del último plan aprobado.",
    "reimport": (
        "Vuelve a importar estos calendarios para la fecha y la zona horaria que "
        "elegiste: {sources}"
    ),
    "stale_limits": (
        "Tus límites cambiaron en otra pestaña. Aquí tienes los más recientes."
    ),
    "stale_rest": (
        "Tus ajustes de descanso cambiaron en otra pestaña. Aquí tienes los más "
        "recientes."
    ),
    "preview_busy": (
        "Todavía estoy calculando tu vista previa anterior. Dame un momento."
    ),
    "preview_expired": (
        "Esta vista previa ya no está actualizada. Vuelve a probar el cambio."
    ),
    "task_not_found": "No encontramos esa tarea en tu espacio.",
    "send_change": "Envía un cambio para ver cómo quedaría.",
    "draft_started": "Este borrador ya empezó. Genera uno nuevo.",
    "approve_to_check_in": "Aprueba este plan antes de contar cómo te fue.",
    "bad_session_start": "La hora de inicio de esa sesión no es válida.",
    "session_not_in_plan": "Esa sesión no forma parte de este plan.",
    "session_not_started": "Esa sesión todavía no empieza.",
    "partial_minutes": (
        "Elige entre 1 y {length} minutos para una sesión que hiciste en parte."
    ),
    "minutes_partly_only": (
        "Los minutos solo se indican para una sesión que hiciste en parte."
    ),
    "timed_minutes_done_only": (
        "Los minutos cronometrados solo cuentan para el trabajo que hiciste."
    ),
    "invalid_approval": (
        "Este plan aprobado ya no encaja con tus datos. Vuelve a planificar para "
        "ajustarlo."
    ),
    "approve_to_download": "Aprueba esta versión del plan antes de descargarla.",
    "download_latest": "Descarga la versión aprobada más reciente.",
    "csrf": (
        "Esta solicitud no vino de la página de Deadline Rescue. Recarga la "
        "página e inténtalo de nuevo."
    ),
    "feed_too_many": (
        "Creaste varios enlaces de calendario seguidos. Inténtalo de nuevo más tarde."
    ),
    "reminder_choice": "Elige Desactivado o una de estas opciones: {choices} minutos.",
    "stale_reminder": (
        "Tu recordatorio cambió en otra pestaña. Aquí tienes el más reciente."
    ),
    "bad_timezone": "No reconocemos esa zona horaria.",
    "delete_failed": (
        "No pudimos borrar parte de tus datos. Inténtalo de nuevo para terminar "
        "de borrarlos."
    ),
}

SCHEDULING_ERRORS: Final = Catalog(_EN, _ES)
