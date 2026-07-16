// Marca Binah — direção A ("o ponto que acende"), escolhida pelo Beny 2026-07-16.
export function Marca() {
  return (
    <span className="marca">
      <svg width="22" height="22" viewBox="0 0 132 132" aria-hidden="true">
        <polyline
          points="16,88 46,84 72,76"
          fill="none"
          stroke="currentColor"
          strokeWidth="10"
          strokeLinecap="round"
          strokeLinejoin="round"
        />
        <circle cx="102" cy="48" r="14" fill="#e08a00" />
      </svg>
      b<span style={{ color: "var(--ambar-texto)" }}>i</span>nah
    </span>
  );
}
