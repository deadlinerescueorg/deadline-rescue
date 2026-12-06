/** Texto en español del chat del asistente de planificación. */
export default {
  "agentChat.title": "Asistente de planificación",
  "agentChat.intro":
    "Cuéntale qué cambió, por ejemplo “perdí el jueves por la tarde” o “terminé una hora del informe de laboratorio”. Te sugiere cambios; no pasa nada hasta que los apliques o los apruebes.",
  "agentChat.keyPrompt":
    "Agrega tu propia clave de Gemini o de OpenRouter para usar el asistente.",
  "agentChat.keyPromptHint": "Todo lo demás en la página funciona sin ella.",
  "agentChat.addKey": "Agregar una clave",
  "agentChat.tryOne": "Prueba con una de estas:",
  "agentChat.conversation": "Conversación",
  "agentChat.you": "Tú",
  "agentChat.assistant": "Asistente",
  "agentChat.sending": "Enviando…",
  "agentChat.openSettings": "Abrir ajustes",
  "agentChat.downloadCalendar": "Descargar tu calendario",
  "agentChat.proposedChanges": "Cambios propuestos",
  "agentChat.apply": "Aplicar",
  "agentChat.working": "El asistente está trabajando…",
  "agentChat.message": "Mensaje",
  "agentChat.placeholder":
    "Perdí el jueves por la tarde por un evento del club. Vuelve a planificar mi semana.",
  "agentChat.attached": "Adjunto: {name}",
  "agentChat.attach": "Adjuntar un PDF o .ics",
  "agentChat.attachHint": "(PDF del programa del curso o calendario, opcional)",
  "agentChat.send": "Enviar",
  "agentChat.sendHint": "Ctrl+Enter (⌘+Enter en Mac) envía el mensaje.",
  "agentChat.actionLog": "Registro de acciones ({count})",
  "agentChat.noActions": "Todavía no hay acciones del asistente.",
  "agentChat.clear": "Borrar la conversación",
  "agentChat.confirmClear":
    "¿Borrar la conversación? Se eliminan el chat, el registro de acciones, las propuestas pendientes y lo que el asistente recuerda. Tus tareas y tus planes no se ven afectados.",
  "agentChat.loadFailed": "No se pudo cargar la conversación. {message}",
  "agentChat.requestFailed":
    "La solicitud al asistente falló. Inténtalo de nuevo.",
  "agentChat.proposalsRefreshFailed":
    "No se pudo actualizar la lista de propuestas. Recarga la página para ver cuáles siguen pendientes.",
  "agentChat.reloadFailed":
    "El cambio se guardó, pero la página no pudo recargarse. Actualiza para verlo.",

  "agentChat.starter.week": "Planifica mi semana según lo que vence.",
  "agentChat.starter.progress":
    "Terminé una hora de mi informe de laboratorio.",
  "agentChat.starter.lost":
    "Perdí el jueves por la tarde por un evento del club.",

  "agentChat.outcome.clarification": "Necesita tu respuesta",
  "agentChat.outcome.blocker": "No se pudo terminar",

  "agentChat.status.ok": "Listo",
  "agentChat.status.error": "Falló",
  "agentChat.status.flagged": "Marcado",
  "agentChat.status.applied": "Aplicado",
  "agentChat.status.dismissed": "Descartado",
  "agentChat.status.rejected": "Rechazado",

  "agentChat.planStatus.feasible": "listo",
  "agentChat.planStatus.optimal": "listo",
  "agentChat.planStatus.triage":
    "listo, aunque algunas tareas tendrán menos tiempo",

  "agentChat.applied": "Aplicado: {summary}",
  "agentChat.appliedPlanError":
    "Aplicado: {summary} No se actualizó el plan: {error}",
  "agentChat.appliedPlanStatus": "Aplicado: {summary} El plan está {status}.",

  "agentChat.action.get_workspace": "Leyó tu espacio de trabajo",
  "agentChat.action.search_memory": "Buscó en las tareas guardadas",
  "agentChat.action.parse_instructions": "Leyó las instrucciones pegadas",
  "agentChat.action.parse_attachment": "Leyó el PDF adjunto",
  "agentChat.action.import_calendar_attachment":
    "Importó el calendario adjunto",
  "agentChat.action.generate_plan": "Preparó un plan",
  "agentChat.action.replan": "Replanificó",
  "agentChat.action.validate_plan": "Revisó un plan",
  "agentChat.action.export_calendar": "Preparó la descarga del calendario",
  "agentChat.action.propose_progress": "Propuso registrar avance",
  "agentChat.action.propose_task_update": "Propuso un cambio en una tarea",
  "agentChat.action.propose_constraints": "Propuso nuevos límites",
  "agentChat.action.propose_rest_update": "Propuso un cambio de descanso",
  "agentChat.action.propose_task_kind": "Propuso marcar un examen",
  "agentChat.action.ask_student": "Te hizo una pregunta",
  "agentChat.action.log_progress": "Registrar avance",
  "agentChat.action.update_task": "Cambio en una tarea",
  "agentChat.action.set_constraints": "Cambio de límites",
  "agentChat.action.set_rest": "Cambio de descanso",
  "agentChat.action.set_task_kind": "Marca de examen",
  "agentChat.action.untrusted_data": "Se ignoraron instrucciones del documento",
  "agentChat.action.model": "Asistente",
};
