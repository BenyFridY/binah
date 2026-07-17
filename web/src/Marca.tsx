// Marca Binah — direção A ("o ponto que acende"), escolhida pelo Beny 2026-07-16.
// Top bar pedida em 2026-07-17: lockup maior, presente em todas as páginas.
import { Link } from "react-router-dom";

export function Marca({ tamanho = 22 }: { tamanho?: number }) {
  return (
    <span className="marca">
      <svg width={tamanho} height={tamanho} viewBox="0 0 132 132" aria-hidden="true">
        <polyline
          points="16,88 46,84 72,76"
          fill="none"
          stroke="currentColor"
          strokeWidth="10"
          strokeLinecap="round"
          strokeLinejoin="round"
        />
        <circle className="marca-ponto" cx="102" cy="48" r="14" fill="#e08a00" />
      </svg>
      b<span style={{ color: "var(--ambar-texto)" }}>i</span>nah
    </span>
  );
}

export function TopBar() {
  return (
    <header className="topbar">
      <div className="topbar-inner">
        <Link to="/" className="topbar-marca" aria-label="Binah — início">
          <Marca tamanho={30} />
        </Link>
        <span className="topbar-tag">análise de disclosure · B3</span>
        <nav className="topbar-nav" aria-label="navegação principal">
          <Link to="/">carteira</Link>
          <span className="topbar-hebraico" title="binah — entendimento">
            בינה
          </span>
        </nav>
      </div>
    </header>
  );
}
