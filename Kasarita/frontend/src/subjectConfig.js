export const DEFAULT_SUBJECT_ACCENT_COLOR = '#8b5cf6'

export function getSubjectColors(subjects, accentColor = DEFAULT_SUBJECT_ACCENT_COLOR) {
  const color = /^#[\da-f]{6}$/i.test(accentColor)
    ? accentColor
    : DEFAULT_SUBJECT_ACCENT_COLOR

  return Object.fromEntries(subjects.map((subject) => [
    subject,
    { color, gradient: color }
  ]))
}
