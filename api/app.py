"""App do produto (Etapa 11) — API do dossiê §16.1 + SPA (web/dist) + feedback.

Piloto: uvicorn em 127.0.0.1, sem auth — auth/RLS/cifra de carteira são
pendência pré-deploy registrada (§7.8). Factory testável (precedente
alerts/painel.criar_painel).

Uso: uv run python -m api.app  (http://127.0.0.1:8000)
"""

from pathlib import Path

import sqlalchemy as sa
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy.orm import Session

from alerts.gerar_alertas import versoes_padrao
from api import aluguel, debentures, dossie, esquemas, numeros, placar
from api.carteira import rotas_carteira
from api.feedback import rotas_feedback
from core.config import Settings
from core.models import (
    Company,
    CompanyAlias,
    Document,
    Financial,
    Portfolio,
    PortfolioPosition,
    Price,
    ToneScore,
)
from signals.identidade import carregar_seed_speakers

_DIST_PADRAO = Path(__file__).resolve().parent.parent / "web" / "dist"


def criar_app(engine: sa.Engine, *, settings: Settings, dist_dir: Path | None = None) -> FastAPI:
    app = FastAPI(title="Analista B3 — dossiê (piloto)")
    versoes = versoes_padrao(settings.extraction_modelo)
    seed = carregar_seed_speakers()[1]

    def _empresa(codigo_cvm: int, sessao: Session) -> Company:
        company = sessao.execute(
            sa.select(Company).where(Company.codigo_cvm == codigo_cvm)
        ).scalar_one_or_none()
        if company is None:
            raise HTTPException(status_code=404, detail="empresa fora do universo")
        return company

    def _distintas(sessao: Session, coluna: sa.orm.Mapped[int]) -> int:
        return sessao.execute(sa.select(sa.func.count(sa.distinct(coluna)))).scalar_one()

    @app.get("/api/saude")
    def saude() -> esquemas.Saude:
        with Session(engine) as sessao:
            cobertura = {
                "empresas": sessao.execute(
                    sa.select(sa.func.count()).select_from(Company)
                ).scalar_one(),
                "com_documentos": _distintas(sessao, Document.company_id),
                "com_balancos": _distintas(sessao, Financial.company_id),
                "com_calls": _distintas(sessao, ToneScore.company_id),
            }
            # recência global (caso DIRR3: base parada = dossiê velho sem avisar)
            base_ate = {
                "documentos": dossie.ultima_data_iso(sessao, Document.data_entrega),
                "precos": dossie.ultima_data_iso(sessao, Price.data),
            }
        return esquemas.Saude(
            ok=True,
            versoes={
                "sinais": versoes.sinais,
                "fonte": versoes.fonte,
                "diff": versoes.diff,
                "fr": versoes.fr,
            },
            cobertura=cobertura,
            base_ate=base_ate,
        )

    @app.get("/api/empresas")
    def empresas() -> list[esquemas.EmpresaResumo]:
        with Session(engine) as sessao:
            na_carteira = {
                company_id
                for (company_id,) in sessao.execute(
                    sa.select(PortfolioPosition.company_id).where(
                        PortfolioPosition.removido_em.is_(None)
                    )
                ).all()
            }
            com_calls = {
                company_id
                for (company_id,) in sessao.execute(
                    sa.select(ToneScore.company_id).distinct()
                ).all()
            }
            tickers_por_empresa: dict[int, list[str]] = {}
            for company_id, valor in sessao.execute(
                sa.select(CompanyAlias.company_id, CompanyAlias.valor)
                .where(CompanyAlias.tipo == "ticker")
                .order_by(CompanyAlias.valor)
            ).all():
                tickers_por_empresa.setdefault(company_id, []).append(valor)
            return [
                esquemas.EmpresaResumo(
                    codigo_cvm=c.codigo_cvm,
                    nome_pregao=c.nome_pregao,
                    setor=c.setor,
                    situacao=c.situacao,
                    tickers=tickers_por_empresa.get(c.id, []),
                    na_carteira=c.id in na_carteira,
                    tem_calls=c.id in com_calls,
                )
                for c in sessao.execute(sa.select(Company).order_by(Company.nome_pregao)).scalars()
            ]

    @app.get("/api/empresas/{codigo_cvm}/dossie")
    def cabecalho(codigo_cvm: int) -> esquemas.Cabecalho:
        with Session(engine) as sessao:
            return dossie.cabecalho(sessao, _empresa(codigo_cvm, sessao), versoes)

    @app.get("/api/empresas/{codigo_cvm}/tom")
    def tom(codigo_cvm: int) -> esquemas.SerieTom:
        with Session(engine) as sessao:
            return dossie.serie_de_tom(sessao, _empresa(codigo_cvm, sessao), versoes, seed)

    @app.get("/api/empresas/{codigo_cvm}/tom/{transcript_id}/speakers/{speaker}")
    def tom_detalhe(codigo_cvm: int, transcript_id: int, speaker: str) -> esquemas.DetalheTom:
        with Session(engine) as sessao:
            detalhe = dossie.detalhe_tom(
                sessao, _empresa(codigo_cvm, sessao), transcript_id, speaker, versoes, seed
            )
            if detalhe is None:
                raise HTTPException(status_code=404, detail="tom sem payload para este speaker")
            return detalhe

    @app.get("/api/empresas/{codigo_cvm}/insiders")
    def insiders(codigo_cvm: int, meses: int = 24) -> esquemas.InsidersResposta:
        with Session(engine) as sessao:
            return dossie.insiders(sessao, _empresa(codigo_cvm, sessao), versoes, seed, meses=meses)

    @app.get("/api/empresas/{codigo_cvm}/aluguel")
    def aluguel_empresa(codigo_cvm: int) -> esquemas.AluguelResposta:
        with Session(engine) as sessao:
            return aluguel.montar_aluguel(sessao, _empresa(codigo_cvm, sessao))

    @app.get("/api/empresas/{codigo_cvm}/debentures")
    def debentures_empresa(codigo_cvm: int) -> esquemas.DebenturesResposta:
        with Session(engine) as sessao:
            return debentures.montar_debentures(sessao, _empresa(codigo_cvm, sessao))

    @app.get("/api/empresas/{codigo_cvm}/numeros")
    def numeros_empresa(codigo_cvm: int) -> esquemas.NumerosResposta:
        with Session(engine) as sessao:
            return numeros.montar_numeros(sessao, _empresa(codigo_cvm, sessao))

    @app.get("/api/empresas/{codigo_cvm}/placar")
    def placar_empresa(codigo_cvm: int) -> esquemas.PlacarResposta:
        with Session(engine) as sessao:
            return placar.montar_placar(sessao, _empresa(codigo_cvm, sessao), versoes)

    @app.get("/api/placares")
    def placares() -> list[esquemas.PlacarResumo]:
        with Session(engine) as sessao:
            return placar.ranking_placares(sessao, versoes)

    @app.get("/api/empresas/{codigo_cvm}/promessas")
    def promessas(codigo_cvm: int) -> list[esquemas.Promessa]:
        with Session(engine) as sessao:
            return dossie.promessas(
                sessao, _empresa(codigo_cvm, sessao), versoes, com_confronto=True
            )

    @app.get("/api/empresas/{codigo_cvm}/red-flags")
    def red_flags(codigo_cvm: int, ativas: int = 0) -> list[esquemas.RedFlagItem]:
        with Session(engine) as sessao:
            return dossie.red_flags(
                sessao, _empresa(codigo_cvm, sessao), versoes, apenas_ativas=bool(ativas)
            )

    @app.get("/api/empresas/{codigo_cvm}/documentos")
    def documentos(
        codigo_cvm: int,
        categoria: str | None = None,
        de: str | None = None,
        ate: str | None = None,
        q: str | None = None,
        pagina: int = 1,
    ) -> esquemas.PaginaDocumentos:
        with Session(engine) as sessao:
            return dossie.documentos(
                sessao,
                _empresa(codigo_cvm, sessao),
                categoria=categoria,
                de=de,
                ate=ate,
                q=q,
                pagina=pagina,
            )

    @app.get("/api/briefing/preview")
    def briefing_preview(data: str | None = None) -> esquemas.BriefingPreview:
        """Espelha EXATAMENTE o payload do job (mesma montar_briefing)."""
        from datetime import date, datetime

        from alerts.briefing import FUSO_SP, montar_briefing

        dia = date.fromisoformat(data) if data else datetime.now(tz=FUSO_SP).date()
        with Session(engine) as sessao:
            carteira = sessao.execute(sa.select(Portfolio).order_by(Portfolio.id)).scalars().first()
        if carteira is None:
            raise HTTPException(status_code=404, detail="nenhuma carteira — rode o seed")
        briefing = montar_briefing(
            engine, data=dia, portfolio_id=carteira.id, base_url=settings.app_base_url
        )
        return esquemas.BriefingPreview(
            data=dia.isoformat(),
            carteira=carteira.nome,
            eventos=[
                esquemas.EventoBriefing(
                    codigo_cvm=e.codigo_cvm,
                    nome_empresa=e.nome_empresa,
                    categoria=e.categoria,
                    linha=e.linha,
                    link=e.link,
                )
                for e in (briefing.eventos if briefing else [])
            ],
        )

    app.include_router(rotas_carteira(engine, revisor=settings.alerts_revisor))
    app.include_router(rotas_feedback(engine, revisor=settings.alerts_revisor))

    # SPA (build do web/) — fallback: rota profunda devolve o index.html.
    dist = dist_dir if dist_dir is not None else _DIST_PADRAO
    indice = dist / "index.html"
    if indice.exists():
        pasta_assets = dist / "assets"
        if pasta_assets.is_dir():
            app.mount("/assets", StaticFiles(directory=pasta_assets), name="assets")

        raiz_dist = dist.resolve()

        @app.get("/{caminho:path}", include_in_schema=False)
        def spa(caminho: str) -> FileResponse:
            if caminho:
                alvo = (dist / caminho).resolve()
                # contenção: nunca servir arquivo fora de web/dist — path traversal
                # via `..` de cliente que não normaliza (curl --path-as-is). (gap-3-3)
                if alvo.is_file() and alvo.is_relative_to(raiz_dist):
                    return FileResponse(alvo)
            return FileResponse(indice)

    return app


def main() -> int:
    import uvicorn

    settings = Settings()
    engine = sa.create_engine(settings.database_url)
    app = criar_app(engine, settings=settings)
    # 127.0.0.1 de propósito: app sem auth NUNCA sai do laptop no piloto (§7.8).
    uvicorn.run(app, host="127.0.0.1", port=8000)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
