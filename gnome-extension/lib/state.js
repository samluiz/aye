// Minimal state enum for Aye GNOME extension

export const State = Object.freeze({
    DISCONNECTED: 'disconnected',
    BACKEND_STARTING: 'backend-starting',
    IDLE: 'idle',
    LISTENING: 'listening',
    TRANSCRIBING: 'transcribing',
    THINKING: 'thinking',
    ANSWERING: 'answering',
    SPEAKING: 'speaking',
    APPROVAL_REQUIRED: 'approval_required',
    ERROR: 'error',
});
