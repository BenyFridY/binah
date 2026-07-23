// Marca Binah — direção A ("o ponto que acende"), escolhida pelo Beny 2026-07-16.
// Top bar pedida em 2026-07-17: lockup maior, presente em todas as páginas.
import { Link } from "react-router-dom";

export function TopBar() {
  return (
    <header className="topbar">
      <div className="topbar-inner">
        <Link to="/" className="topbar-marca" aria-label="Binah — início">
          <svg
            className="topbar-emblema"
            width="42"
            height="42"
            viewBox="0 0 132 132"
            aria-hidden="true"
          >
            <rect width="132" height="132" rx="28" fill="#14161c" />
            <polyline
              points="24,92 52,88 74,80"
              fill="none"
              stroke="#e8eaf0"
              strokeWidth="11"
              strokeLinecap="round"
              strokeLinejoin="round"
            />
            <circle className="marca-ponto" cx="100" cy="46" r="15" fill="#eda100" />
          </svg>
          <span className="topbar-nome">
            b<span className="i">i</span>nah
          </span>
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
