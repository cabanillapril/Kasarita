import assert from 'node:assert/strict'
import test from 'node:test'
import {
  completePomodoroBreak,
  completePomodoroFocus,
  createDefaultPomodoros,
  getPomodoroFocusBlock,
  getPomodoroBreakSecondsLeft,
  isPomodoroFocusComplete,
  validatePomodoroBlocks
} from './pomodoro.js'

test('creates editable default focus and break blocks', () => {
  assert.deepEqual(createDefaultPomodoros(2), [
    { name: 'Pomodoro 1', focusMinutes: 25, breakMinutes: 5 },
    { name: 'Pomodoro 2', focusMinutes: 25, breakMinutes: 5 }
  ])
})

test('validates names and per-block minute values', () => {
  assert.equal(validatePomodoroBlocks(createDefaultPomodoros(1)), '')
  assert.match(validatePomodoroBlocks([{ name: ' ', focusMinutes: 25, breakMinutes: 5 }]), /name/)
  assert.match(validatePomodoroBlocks([{ name: 'Study', focusMinutes: 0, breakMinutes: 5 }]), /Focus time/)
  assert.match(validatePomodoroBlocks([{ name: 'Study', focusMinutes: 25, breakMinutes: '' }]), /Break time/)
  assert.match(validatePomodoroBlocks([{ name: 'Study', focusMinutes: 25, breakMinutes: -1 }]), /Break time/)
})

test('focus completion starts the configured break and then advances to the next block', () => {
  const program = {
    id: 'program-1',
    blocks: createDefaultPomodoros(2),
    currentIndex: 0,
    phase: 'focus'
  }
  const breaking = completePomodoroFocus(program, 0)
  assert.equal(breaking.phase, 'break')
  assert.equal(getPomodoroBreakSecondsLeft(breaking, 0), 300)
  assert.equal(getPomodoroBreakSecondsLeft(breaking, 60000), 240)
  assert.equal(completePomodoroBreak(breaking).currentIndex, 1)
})

test('timer expiry completes the matching Pomodoro focus despite elapsed-time rounding', () => {
  const program = {
    currentSessionId: 'stale-session-id',
    subjectId: 'subject-1',
    blocks: createDefaultPomodoros(1),
    currentIndex: 0,
    phase: 'focus'
  }
  const session = {
    id: 'session-1',
    subject_id: 'subject-1',
    duration_minutes: 25,
    pomodoro: true
  }
  const block = getPomodoroFocusBlock(program, session)

  assert.ok(block)
  assert.equal(isPomodoroFocusComplete(block, 1499), false)
  assert.equal(isPomodoroFocusComplete(block, 1500), true)
  assert.equal(getPomodoroFocusBlock(program, { ...session, pomodoro: false }), null)
})

test('finishes after the final focus and skips zero-minute breaks', () => {
  const finalFocus = {
    blocks: createDefaultPomodoros(1),
    currentIndex: 0,
    phase: 'focus'
  }
  assert.equal(completePomodoroFocus(finalFocus), null)

  const noBreak = {
    blocks: [
      { name: 'First', focusMinutes: 25, breakMinutes: 0 },
      { name: 'Second', focusMinutes: 20, breakMinutes: 5 }
    ],
    currentIndex: 0,
    phase: 'focus'
  }
  assert.equal(completePomodoroFocus(noBreak).currentIndex, 1)
})
