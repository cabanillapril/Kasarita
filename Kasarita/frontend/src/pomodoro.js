export const MAX_POMODOROS = 20

export function createDefaultPomodoros(count) {
  return Array.from({ length: count }, (_, index) => ({
    name: `Pomodoro ${index + 1}`,
    focusMinutes: 25,
    breakMinutes: 5
  }))
}

export function validatePomodoroBlocks(blocks) {
  if (!Array.isArray(blocks) || blocks.length < 1 || blocks.length > MAX_POMODOROS) {
    return 'Choose between 1 and 20 Pomodoros.'
  }

  for (let index = 0; index < blocks.length; index += 1) {
    const block = blocks[index]
    if (!block || typeof block.name !== 'string' || !block.name.trim()) {
      return `Enter a name for Pomodoro ${index + 1}.`
    }
    if (block.name.trim().length > 60) {
      return `Pomodoro ${index + 1} names must be 60 characters or fewer.`
    }
    const focusMinutes = Number(block.focusMinutes)
    const breakMinutes = Number(block.breakMinutes)
    if (!Number.isInteger(focusMinutes) || focusMinutes < 1 || focusMinutes > 240) {
      return `Focus time for Pomodoro ${index + 1} must be between 1 and 240 minutes.`
    }
    if (typeof block.breakMinutes === 'string' && !block.breakMinutes.trim()) {
      return `Break time for Pomodoro ${index + 1} must be between 0 and 240 minutes.`
    }
    if (!Number.isInteger(breakMinutes) || breakMinutes < 0 || breakMinutes > 240) {
      return `Break time for Pomodoro ${index + 1} must be between 0 and 240 minutes.`
    }
  }

  return ''
}

export function getPomodoroFocusBlock(program, session) {
  if (program?.phase !== 'focus' || !session) return null
  const block = program.blocks?.[program.currentIndex]
  if (!block) return null
  const sessionMatchesProgram = program.currentSessionId === session.id
  const sessionDetailsMatch = (
    session.pomodoro &&
    program.subjectId === session.subject_id &&
    Number(block.focusMinutes) === Number(session.duration_minutes)
  )
  if (!sessionMatchesProgram && !sessionDetailsMatch) return null
  return block
}

export function isPomodoroFocusComplete(block, elapsedSeconds) {
  return Boolean(
    block &&
    elapsedSeconds >= Number(block.focusMinutes) * 60
  )
}

export function getPomodoroBreakSecondsLeft(program, now = Date.now()) {
  if (!program || program.phase !== 'break') return 0
  const block = program.blocks[program.currentIndex]
  if (!block || !program.breakStartedAt) return 0
  const stoppedAt = program.breakPausedAt ? Date.parse(program.breakPausedAt) : now
  const elapsedSeconds = Math.max(
    0,
    Math.floor((stoppedAt - Date.parse(program.breakStartedAt)) / 1000) -
      Number(program.breakPausedSeconds || 0)
  )
  return Math.max(0, block.breakMinutes * 60 - elapsedSeconds)
}

export function completePomodoroFocus(program, now = Date.now()) {
  if (!program || program.phase !== 'focus') return null
  const currentBlock = program.blocks[program.currentIndex]
  if (!currentBlock) return null
  const nextIndex = program.currentIndex + 1
  if (nextIndex >= program.blocks.length) return null

  if (Number(currentBlock.breakMinutes) === 0) {
    return {
      ...program,
      currentIndex: nextIndex,
      phase: 'focus',
      currentSessionId: null,
      breakStartedAt: null,
      breakPausedAt: null,
      breakPausedSeconds: 0
    }
  }

  return {
    ...program,
    phase: 'break',
    currentSessionId: null,
    breakStartedAt: new Date(now).toISOString(),
    breakPausedAt: null,
    breakPausedSeconds: 0
  }
}

export function completePomodoroBreak(program) {
  if (!program || program.phase !== 'break') return null
  const nextIndex = program.currentIndex + 1
  if (nextIndex >= program.blocks.length) return null
  return {
    ...program,
    currentIndex: nextIndex,
    phase: 'focus',
    currentSessionId: null,
    breakStartedAt: null,
    breakPausedAt: null,
    breakPausedSeconds: 0
  }
}
