/** English text for the planning assistant chat. */
export default {
  "agentChat.title": "Planning assistant",
  "agentChat.intro":
    "Tell it what changed, like “I lost Thursday evening” or “I finished an hour of the lab report.” It suggests changes; nothing happens until you apply or approve it.",
  "agentChat.keyPrompt":
    "Add your own Gemini or OpenRouter key to use the assistant.",
  "agentChat.keyPromptHint": "Everything else on the page works without one.",
  "agentChat.addKey": "Add a key",
  "agentChat.tryOne": "Try one of these:",
  "agentChat.conversation": "Conversation",
  "agentChat.you": "You",
  "agentChat.assistant": "Assistant",
  "agentChat.sending": "Sending…",
  "agentChat.openSettings": "Open Settings",
  "agentChat.downloadCalendar": "Download your calendar",
  "agentChat.proposedChanges": "Proposed changes",
  "agentChat.apply": "Apply",
  "agentChat.working": "Assistant is working…",
  "agentChat.message": "Message",
  "agentChat.placeholder":
    "I lost Thursday evening to a club event. Replan my week.",
  "agentChat.attached": "Attached: {name}",
  "agentChat.attach": "Attach a PDF or .ics",
  "agentChat.attachHint": "(optional syllabus PDF or calendar)",
  "agentChat.send": "Send",
  "agentChat.sendHint": "Ctrl+Enter (⌘+Enter on a Mac) sends.",
  "agentChat.actionLog": "Action log ({count})",
  "agentChat.noActions": "No assistant actions yet.",
  "agentChat.clear": "Clear conversation",
  "agentChat.confirmClear":
    "Clear the conversation? This deletes the chat, the action log, pending proposals and what the assistant remembers. Your assignments and plans are not affected.",
  "agentChat.loadFailed": "Could not load the conversation. {message}",
  "agentChat.requestFailed": "The assistant request failed. Try again.",
  "agentChat.proposalsRefreshFailed":
    "The proposal list could not refresh. Reload the page to see which proposals are still pending.",
  "agentChat.reloadFailed":
    "The change was saved, but the page could not reload. Refresh to see it.",

  // Starters shown in an empty conversation; a tap puts one in the box.
  "agentChat.starter.week": "Plan my week around what’s due.",
  "agentChat.starter.progress": "I finished an hour of my lab report.",
  "agentChat.starter.lost": "I lost Thursday evening to a club event.",

  // Badges on assistant replies.
  "agentChat.outcome.clarification": "Needs your answer",
  "agentChat.outcome.blocker": "Couldn’t finish",

  // Status of one action-log entry.
  "agentChat.status.ok": "Done",
  "agentChat.status.error": "Failed",
  "agentChat.status.flagged": "Flagged",
  "agentChat.status.applied": "Applied",
  "agentChat.status.dismissed": "Dismissed",
  "agentChat.status.rejected": "Rejected",

  // Where a plan stands after a proposal is applied.
  "agentChat.planStatus.feasible": "ready",
  "agentChat.planStatus.optimal": "ready",
  "agentChat.planStatus.triage": "ready, with some work getting less time",

  // Note added to the conversation after Apply.
  "agentChat.applied": "Applied: {summary}",
  "agentChat.appliedPlanError":
    "Applied: {summary} The plan was not updated: {error}",
  "agentChat.appliedPlanStatus": "Applied: {summary} The plan is {status}.",

  // Student-facing names for tool and log entries.
  "agentChat.action.get_workspace": "Read your workspace",
  "agentChat.action.search_memory": "Searched saved assignments",
  "agentChat.action.parse_instructions": "Read pasted instructions",
  "agentChat.action.parse_attachment": "Read attached PDF",
  "agentChat.action.import_calendar_attachment": "Imported attached calendar",
  "agentChat.action.generate_plan": "Drafted a plan",
  "agentChat.action.replan": "Replanned",
  "agentChat.action.validate_plan": "Checked a plan",
  "agentChat.action.export_calendar": "Prepared calendar download",
  "agentChat.action.propose_progress": "Proposed logging progress",
  "agentChat.action.propose_task_update": "Proposed an assignment change",
  "agentChat.action.propose_constraints": "Proposed new limits",
  "agentChat.action.propose_rest_update": "Proposed a rest change",
  "agentChat.action.propose_task_kind": "Proposed marking an exam",
  "agentChat.action.ask_student": "Asked you a question",
  "agentChat.action.log_progress": "Log progress",
  "agentChat.action.update_task": "Assignment change",
  "agentChat.action.set_constraints": "Limit change",
  "agentChat.action.set_rest": "Rest change",
  "agentChat.action.set_task_kind": "Exam marking",
  "agentChat.action.untrusted_data": "Document instructions ignored",
  "agentChat.action.model": "Assistant",
};
