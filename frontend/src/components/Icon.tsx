type IconName =
  | 'box'
  | 'service'
  | 'service-diagnostics'
  | 'service-repair'
  | 'service-dismantle'
  | 'service-install'
  | 'service-transport'
  | 'search'
  | 'arrow'
  | 'check'
  | 'plus'
  | 'bag'
  | 'close'
const paths: Record<IconName, string> = {
  box: 'm12 3 9 5-9 5-9-5 9-5Zm-9 5v9l9 5 9-5V8M12 13v9M7.5 5.5l9 5',
  service: 'm14 6 4 4m-9 6-5 5-2-2 5-5m2-6a6 6 0 0 0 8 8l5-5-5 1-3-3 1-5-5 4Z',
  'service-diagnostics': 'M3 5h18v11H3V5Zm5 14h8m-4-3v3M6 11h2.5l1.8-3.5 2.8 6 1.9-2.5H18',
  'service-repair': 'M14.7 6.3a4 4 0 0 0-5.4 5.4l-5.3 5.3a1.5 1.5 0 0 0 2.1 2.1l5.3-5.3a4 4 0 0 0 5.4-5.4l-2.3 2.3-2.1-2.1 2.3-2.3Z',
  'service-dismantle': 'M4 20h16M6 20V10h12v10M12 15V4m-3.5 3.5L12 4l3.5 3.5',
  'service-install': 'M4 20h16M6 20V10h12v10M12 4v11m-3.5-3.5L12 15l3.5-3.5',
  'service-transport': 'M2.5 7h12v9h-12V7Zm12 3h4.2L21.5 13v3h-7v-6Zm-7.5 8a1.75 1.75 0 1 1-3.5 0 1.75 1.75 0 0 1 3.5 0Zm11 0a1.75 1.75 0 1 1-3.5 0 1.75 1.75 0 0 1 3.5 0Z',
  search: 'm21 21-5-5M18 10a8 8 0 1 1-16 0 8 8 0 0 1 16 0Z',
  arrow: 'M4 12h16m-6-6 6 6-6 6',
  check: 'm5 12 4 4L19 6',
  plus: 'M12 5v14M5 12h14',
  bag: 'M5 7h14l1 14H4L5 7Zm3 0V5a4 4 0 0 1 8 0v2',
  close: 'm6 6 12 12M6 18 18 6',
}

export function Icon({
  name,
  className = '',
}: {
  name: IconName
  className?: string
}) {
  return (
    <svg
      className={className}
      width="20"
      height="20"
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.6"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      <path d={paths[name]} />
    </svg>
  )
}
