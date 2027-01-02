export const LEVEL_TITLES = [
  'Seedling',
  'Newcomer',
  'Explorer',
  'Apprentice',
  'Scholar',
  'Focused Scholar',
  'Expert',
  'Deep Thinker',
  'Elite Scholar',
  'Mentor',
  'Sage',
  'Master',
  'Luminary',
  'Grandmaster',
  'Legend'
]

export function getLevelTitle(level) {
  return LEVEL_TITLES[level - 1] || `Level ${level} Scholar`
}

export const XP_MILESTONES = [
  { label: 'Levels 1–3 · Newcomer', xp: 750, color: 'var(--accent-violet)' },
  { label: 'Levels 4–6 · Scholar', xp: 1500, color: 'var(--accent-violet)' },
  { label: 'Levels 7–9 · Expert', xp: 2250, color: 'var(--accent-violet)' },
  { label: 'Levels 10–12 · Master', xp: 3000, color: 'var(--accent-violet)' },
  { label: 'Levels 13–15 · Legend', xp: 3750, color: 'var(--accent-violet)' }
]
