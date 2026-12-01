// The Accessibility module's standards and countries: stable ids and ISO
// alpha-2 codes, also validated by the API (apps/api/src/api/accessibility.py)
// — keep the two lists in step.

export type Standard = { id: string; name: string; desc: string; region: string }

export const STANDARDS: Standard[] = [
  { id: 'wcag22', name: 'WCAG 2.2', desc: 'W3C guidelines, Level A and AA', region: 'Global' },
  { id: 'wcag21', name: 'WCAG 2.1', desc: 'W3C guidelines, Level A and AA', region: 'Global' },
  { id: 'wcag20', name: 'WCAG 2.0', desc: 'W3C guidelines, Level A and AA', region: 'Global' },
  { id: 's508', name: 'Section 508', desc: 'US federal ICT accessibility', region: 'United States' },
  { id: 'ada', name: 'ADA', desc: 'Americans with Disabilities Act', region: 'United States' },
  { id: 'en301549', name: 'EN 301 549', desc: 'European ICT accessibility requirements', region: 'European Union' },
  { id: 'aoda', name: 'AODA', desc: 'Accessibility for Ontarians with Disabilities Act', region: 'Canada' },
  { id: 'psbar', name: 'UK PSBAR 2018', desc: 'Public sector websites and apps regulations', region: 'United Kingdom' },
  { id: 'rgaa', name: 'RGAA 4.1', desc: 'French general accessibility framework', region: 'France' },
  { id: 'bitv', name: 'BITV 2.0', desc: 'German barrier-free IT ordinance', region: 'Germany' },
  { id: 'jis', name: 'JIS X 8341-3', desc: 'Japanese web accessibility standard', region: 'Japan' },
  { id: 'is5568', name: 'IS 5568', desc: 'Israeli web accessibility standard', region: 'Israel' },
]
export const STANDARD_BY_ID: Record<string, Standard> = Object.fromEntries(STANDARDS.map((s) => [s.id, s]))

export const EU = 'AT BE BG HR CY CZ DK EE FI FR DE GR HU IE IT LV LT LU MT NL PL PT RO SK SI ES SE'.split(' ')
export const COUNTRIES = (
  [
    ['AR', 'Argentina'], ['AU', 'Australia'], ['AT', 'Austria'], ['BE', 'Belgium'], ['BR', 'Brazil'], ['BG', 'Bulgaria'],
    ['CA', 'Canada'], ['CL', 'Chile'], ['CN', 'China'], ['CO', 'Colombia'], ['HR', 'Croatia'], ['CY', 'Cyprus'],
    ['CZ', 'Czechia'], ['DK', 'Denmark'], ['EG', 'Egypt'], ['EE', 'Estonia'], ['FI', 'Finland'], ['FR', 'France'],
    ['DE', 'Germany'], ['GR', 'Greece'], ['HK', 'Hong Kong'], ['HU', 'Hungary'], ['IN', 'India'], ['ID', 'Indonesia'],
    ['IE', 'Ireland'], ['IL', 'Israel'], ['IT', 'Italy'], ['JP', 'Japan'], ['KE', 'Kenya'], ['LV', 'Latvia'],
    ['LT', 'Lithuania'], ['LU', 'Luxembourg'], ['MY', 'Malaysia'], ['MT', 'Malta'], ['MX', 'Mexico'], ['NL', 'Netherlands'],
    ['NZ', 'New Zealand'], ['NG', 'Nigeria'], ['NO', 'Norway'], ['PH', 'Philippines'], ['PL', 'Poland'], ['PT', 'Portugal'],
    ['QA', 'Qatar'], ['RO', 'Romania'], ['SA', 'Saudi Arabia'], ['SG', 'Singapore'], ['SK', 'Slovakia'], ['SI', 'Slovenia'],
    ['ZA', 'South Africa'], ['KR', 'South Korea'], ['ES', 'Spain'], ['SE', 'Sweden'], ['CH', 'Switzerland'], ['TW', 'Taiwan'],
    ['TH', 'Thailand'], ['TR', 'Türkiye'], ['AE', 'United Arab Emirates'], ['GB', 'United Kingdom'], ['US', 'United States'], ['VN', 'Vietnam'],
  ] as const
).map(([code, name]) => ({ code, name }))
export type Country = (typeof COUNTRIES)[number]

// Standards commonly referenced in a country; any other EU member gets EN 301 549.
export const SUGGESTED: Record<string, string[]> = { US: ['s508', 'ada'], CA: ['aoda'], GB: ['psbar'], FR: ['rgaa', 'en301549'], DE: ['bitv', 'en301549'], JP: ['jis'], IL: ['is5568'] }
