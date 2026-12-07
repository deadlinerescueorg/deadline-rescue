"""English and Spanish text for rest-rule and exam proposals (``agent.rest_changes``).

The card the student reads is written by the server in the language of the turn,
not by the model, so it states exactly what Apply will do. Each change is one
calm sentence; the last sentence says what happens to the current plan. Both
languages of a key use the same ``{fields}``. ``rest_changed`` is the 409 the
student sees when their rest rules changed after the proposal was made.
"""

from typing import Final

from scheduling.language import Catalog

_EN: Final[dict[str, str]] = {
    "day_off_one": "Make {days} a day off",
    "day_off_many": "Make {days} days off",
    "day_on_one": "Make {days} a study day again",
    "day_on_many": "Make {days} study days again",
    "meal_add": "Keep {window} free for a meal",
    "meal_remove": "Stop keeping {window} free",
    "window": "{start} to {end}",
    "after_set": "Stop studying after {time}",
    "after_clear": "Remove the latest study time",
    "before_set": "Don't start studying before {time}",
    "before_clear": "Remove the earliest study time",
    "effect_none": "Nothing in your current plan needs to move.",
    "effect_one": "Your plan will move 1 session.",
    "effect_many": "Your plan will move {count} sessions.",
    "effect_day_one": "Your plan will move {day}'s 1 session.",
    "effect_day_many": "Your plan will move {day}'s {count} sessions.",
    "exam_mark": (
        "Mark {title} as an exam, so new plans spread its review over several days."
    ),
    "exam_unmark": "Mark {title} as an ordinary assignment, not an exam.",
    "rest_changed": (
        "Your rest rules changed since you looked. "
        "Ask the assistant for a fresh suggestion."
    ),
}

_ES: Final[dict[str, str]] = {
    "day_off_one": "Convierte {days} en un día libre",
    "day_off_many": "Convierte {days} en días libres",
    "day_on_one": "Vuelve a usar {days} para estudiar",
    "day_on_many": "Vuelve a usar {days} para estudiar",
    "meal_add": "Reserva de {window} para comer",
    "meal_remove": "Deja de reservar de {window} para comer",
    "window": "{start} a {end}",
    "after_set": "Deja de estudiar después de {time}",
    "after_clear": "Quita la hora límite para estudiar",
    "before_set": "No empieces a estudiar antes de {time}",
    "before_clear": "Quita la hora más temprana para estudiar",
    "effect_none": "Nada de tu plan actual necesita moverse.",
    "effect_one": "Tu plan moverá 1 sesión.",
    "effect_many": "Tu plan moverá {count} sesiones.",
    "effect_day_one": "Tu plan moverá la sesión del {day}.",
    "effect_day_many": "Tu plan moverá las {count} sesiones del {day}.",
    "exam_mark": (
        "Marca {title} como examen, para que los planes nuevos repartan su "
        "repaso en varios días."
    ),
    "exam_unmark": "Marca {title} como tarea normal, no como examen.",
    "rest_changed": (
        "Tus reglas de descanso cambiaron desde la última vez que las viste. "
        "Pídele al asistente una sugerencia nueva."
    ),
}

REST_TEXT: Final = Catalog(_EN, _ES)
