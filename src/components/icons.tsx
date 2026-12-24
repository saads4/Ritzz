interface IconProps {
  className?: string;
}

const base = "shrink-0";

export function IconChevron({ className = "", open }: IconProps & { open: boolean }) {
  return (
    <svg
      viewBox="0 0 12 12"
      className={`${base} ${className} transition-transform duration-150 ${open ? "rotate-90" : ""}`}
      fill="none"
    >
      <path d="M4.5 3L7.5 6L4.5 9" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  );
}

export function IconFolder({ className = "" }: IconProps) {
  return (
    <svg viewBox="0 0 16 16" className={`${base} ${className}`} fill="none">
      <path
        d="M2 4.5C2 3.67157 2.67157 3 3.5 3H6.5L8 4.5H12.5C13.3284 4.5 14 5.17157 14 6V11.5C14 12.3284 13.3284 13 12.5 13H3.5C2.67157 13 2 12.3284 2 11.5V4.5Z"
        stroke="currentColor"
        strokeWidth="1.2"
        strokeLinejoin="round"
      />
    </svg>
  );
}

export function IconFile({ className = "" }: IconProps) {
  return (
    <svg viewBox="0 0 16 16" className={`${base} ${className}`} fill="none">
      <path
        d="M4 2.5H9L12 5.5V13C12 13.2761 11.7761 13.5 11.5 13.5H4.5C4.22386 13.5 4 13.2761 4 13V2.5Z"
        stroke="currentColor"
        strokeWidth="1.2"
        strokeLinejoin="round"
      />
      <path d="M9 2.5V5.5H12" stroke="currentColor" strokeWidth="1.2" strokeLinejoin="round" />
    </svg>
  );
}

export function IconClose({ className = "" }: IconProps) {
  return (
    <svg viewBox="0 0 12 12" className={`${base} ${className}`} fill="none">
      <path d="M3 3L9 9M9 3L3 9" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" />
    </svg>
  );
}

export function IconDot({ className = "" }: IconProps) {
  return (
    <svg viewBox="0 0 12 12" className={`${base} ${className}`} fill="currentColor">
      <circle cx="6" cy="6" r="3" />
    </svg>
  );
}

export function IconPlus({ className = "" }: IconProps) {
  return (
    <svg viewBox="0 0 12 12" className={`${base} ${className}`} fill="none">
      <path d="M6 2.5V9.5M2.5 6H9.5" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" />
    </svg>
  );
}

export function IconFolderPlus({ className = "" }: IconProps) {
  return (
    <svg viewBox="0 0 16 16" className={`${base} ${className}`} fill="none">
      <path
        d="M2 4.5C2 3.67157 2.67157 3 3.5 3H6.5L8 4.5H12.5C13.3284 4.5 14 5.17157 14 6V11.5C14 12.3284 13.3284 13 12.5 13H3.5C2.67157 13 2 12.3284 2 11.5V4.5Z"
        stroke="currentColor"
        strokeWidth="1.2"
        strokeLinejoin="round"
      />
      <path d="M8 7.5V10.5M6.5 9H9.5" stroke="currentColor" strokeWidth="1.2" strokeLinecap="round" />
    </svg>
  );
}

export function IconPlay({ className = "" }: IconProps) {
  return (
    <svg viewBox="0 0 16 16" className={`${base} ${className}`} fill="currentColor">
      <path d="M4.5 3.2C4.5 2.77 4.97 2.51 5.33 2.74L12.5 7.54C12.83 7.76 12.83 8.24 12.5 8.46L5.33 13.26C4.97 13.49 4.5 13.23 4.5 12.8V3.2Z" />
    </svg>
  );
}

export function IconTrash({ className = "" }: IconProps) {
  return (
    <svg viewBox="0 0 16 16" className={`${base} ${className}`} fill="none">
      <path
        d="M3.5 4.5H12.5M6.5 4.5V3.2C6.5 2.87 6.77 2.6 7.1 2.6H8.9C9.23 2.6 9.5 2.87 9.5 3.2V4.5M6.5 7.3V11M9.5 7.3V11M4.3 4.5L4.8 12.4C4.83 12.88 5.23 13.25 5.71 13.25H10.29C10.77 13.25 11.17 12.88 11.2 12.4L11.7 4.5"
        stroke="currentColor"
        strokeWidth="1.1"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
    </svg>
  );
}

export function IconBack({ className = "" }: IconProps) {
  return (
    <svg viewBox="0 0 16 16" className={`${base} ${className}`} fill="none">
      <path d="M9.5 3L5 8L9.5 13" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  );
}

export function IconRefresh({ className = "" }: IconProps) {
  return (
    <svg viewBox="0 0 16 16" className={`${base} ${className}`} fill="none">
      <path
        d="M13 8A5 5 0 1 1 11.5 4.3M13 8V4.5M13 8H9.5"
        stroke="currentColor"
        strokeWidth="1.2"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
    </svg>
  );
}

export function IconPhone({ className = "" }: IconProps) {
  return (
    <svg viewBox="0 0 16 16" className={`${base} ${className}`} fill="none">
      <rect x="5" y="1.5" width="6" height="13" rx="1.3" stroke="currentColor" strokeWidth="1.1" />
      <path d="M7 12.2H9" stroke="currentColor" strokeWidth="1.1" strokeLinecap="round" />
    </svg>
  );
}

export function IconTablet({ className = "" }: IconProps) {
  return (
    <svg viewBox="0 0 16 16" className={`${base} ${className}`} fill="none">
      <rect x="3" y="1.5" width="10" height="13" rx="1.3" stroke="currentColor" strokeWidth="1.1" />
      <path d="M6.8 12.2H9.2" stroke="currentColor" strokeWidth="1.1" strokeLinecap="round" />
    </svg>
  );
}

export function IconLaptop({ className = "" }: IconProps) {
  return (
    <svg viewBox="0 0 16 16" className={`${base} ${className}`} fill="none">
      <rect x="2.5" y="2.5" width="11" height="7.5" rx="1" stroke="currentColor" strokeWidth="1.1" />
      <path d="M1 12.5H15" stroke="currentColor" strokeWidth="1.1" strokeLinecap="round" />
    </svg>
  );
}

/* ---- lab navigation ----------------------------------------------------
   One stroke weight, one 16-unit grid, so the activity rail reads as a set of
   instrument glyphs rather than a pile of borrowed icons. */

function Glyph({ className, children }: IconProps & { children: React.ReactNode }) {
  return (
    <svg
      viewBox="0 0 16 16"
      className={`${base} ${className}`}
      fill="none"
      stroke="currentColor"
      strokeWidth="1.3"
      strokeLinecap="round"
      strokeLinejoin="round"
    >
      {children}
    </svg>
  );
}

export function IconFiles({ className = "" }: IconProps) {
  return (
    <Glyph className={className}>
      <path d="M2.5 3.5h4l1.2 1.6h5.8v7.4H2.5z" />
      <path d="M2.5 7.6h11" strokeOpacity="0.5" />
    </Glyph>
  );
}

export function IconBranch({ className = "" }: IconProps) {
  return (
    <Glyph className={className}>
      <circle cx="4.5" cy="3.6" r="1.6" />
      <circle cx="4.5" cy="12.4" r="1.6" />
      <circle cx="11.5" cy="6.2" r="1.6" />
      <path d="M4.5 5.2v5.6" />
      <path d="M10 7.4c-1.4 1.6-3.2 1.8-5.5 2" />
    </Glyph>
  );
}

export function IconSearch({ className = "" }: IconProps) {
  return (
    <Glyph className={className}>
      <circle cx="7" cy="7" r="4.2" />
      <path d="M10.2 10.2 13.5 13.5" />
    </Glyph>
  );
}

export function IconGraph({ className = "" }: IconProps) {
  return (
    <Glyph className={className}>
      <circle cx="8" cy="3.4" r="1.7" />
      <circle cx="3.4" cy="12" r="1.7" />
      <circle cx="12.6" cy="12" r="1.7" />
      <path d="M6.8 4.9 4.3 10.4M9.2 4.9l2.5 5.5M5.1 12h5.8" strokeOpacity="0.65" />
    </Glyph>
  );
}

export function IconDiagnostics({ className = "" }: IconProps) {
  return (
    <Glyph className={className}>
      <path d="M1.8 8.5h3L6.6 4l2.6 8 1.6-3.5h3.4" />
    </Glyph>
  );
}

export function IconTerminal({ className = "" }: IconProps) {
  return (
    <Glyph className={className}>
      <rect x="1.8" y="2.8" width="12.4" height="10.4" rx="1.6" />
      <path d="M4.6 6.4 6.8 8.3 4.6 10.2M8.6 10.4h3" />
    </Glyph>
  );
}

export function IconGear({ className = "" }: IconProps) {
  return (
    <Glyph className={className}>
      <circle cx="8" cy="8" r="2.3" />
      <path d="M8 1.6v1.8M8 12.6v1.8M14.4 8h-1.8M3.4 8H1.6M12.5 3.5l-1.3 1.3M4.8 11.2l-1.3 1.3M12.5 12.5l-1.3-1.3M4.8 4.8 3.5 3.5" />
    </Glyph>
  );
}

export function IconBell({ className = "" }: IconProps) {
  return (
    <Glyph className={className}>
      <path d="M4 11.2V7.4a4 4 0 1 1 8 0v3.8l1 1.4H3z" />
      <path d="M6.6 14h2.8" />
    </Glyph>
  );
}

export function IconUser({ className = "" }: IconProps) {
  return (
    <Glyph className={className}>
      <circle cx="8" cy="5.6" r="2.6" />
      <path d="M3 13.4c0-2.4 2.2-3.8 5-3.8s5 1.4 5 3.8" />
    </Glyph>
  );
}

export function IconPanelRight({ className = "" }: IconProps) {
  return (
    <Glyph className={className}>
      <rect x="1.8" y="2.8" width="12.4" height="10.4" rx="1.6" />
      <path d="M9.8 2.8v10.4" />
    </Glyph>
  );
}

export function IconStop({ className = "" }: IconProps) {
  return (
    <Glyph className={className}>
      <rect x="4.2" y="4.2" width="7.6" height="7.6" rx="1.2" fill="currentColor" />
    </Glyph>
  );
}
