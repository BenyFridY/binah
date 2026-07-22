"""P1.2 pós-§17 — estudo de evento: os sinais da Binah precedem retorno anormal?

Matemática (AR market-adjusted, CAR por janela de pregões) conferida à mão;
o calendário de pregões vem da própria série (fixture REAL do Yahoo — P1.1);
a integração reusa o gerador de candidatos da Etapa 10 (FR material) e a
carga de preços do P1.1 — nada recalculado de um jeito só do teste.
"""

import json
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session

pytestmark = pytest.mark.integration

FIXTURES = Path(__file__).parent / "fixtures"


def _payload() -> dict[str, Any]:
    corpo: dict[str, Any] = json.loads(
        (FIXTURES / "yahoo_chart_dirr3.json").read_text(encoding="utf-8")
    )
    return corpo


def _serie_fixture() -> Any:
    from ingestion.carga_precos import linhas_do_payload
    from signals.estudo_evento import Serie

    linhas, _ = linhas_do_payload(_payload())
    return Serie(
        datas=[linha.data for linha in linhas],
        fechamentos=[linha.fechamento_ajustado for linha in linhas],
        volumes=[linha.volume for linha in linhas],
    )


def test_car_market_adjusted_conferido_a_mao() -> None:
    from signals.estudo_evento import Serie, calcular_janela, retornos_por_data

    dias = [date(2026, 1, 5), date(2026, 1, 6), date(2026, 1, 7)]
    ativo = Serie(
        datas=dias,
        fechamentos=[Decimal("100"), Decimal("110"), Decimal("121")],
        volumes=[None, None, None],
    )
    ibov = Serie(
        datas=dias,
        fechamentos=[Decimal("100"), Decimal("100"), Decimal("110")],
        volumes=[None, None, None],
    )
    janela = calcular_janela(ativo, retornos_por_data(ibov), ancora=dias[0], de=1, ate=2)
    # dia +1: 10% - 0% = 10%; dia +2: 10% - 10% = 0% → CAR = 10%
    assert janela is not None
    assert janela.car == pytest.approx(0.10)
    assert janela.dias == 2 and janela.parcial is False


def test_janela_conta_pregoes_da_serie_nao_dias_corridos() -> None:
    """Âncora num sábado: o pregão zero é a segunda-feira seguinte; a janela
    anda em pregões REAIS da fixture (16/06 a 06/07/2026, 15 pregões)."""
    from signals.estudo_evento import calcular_janela, retornos_por_data

    serie = _serie_fixture()
    assert date(2026, 6, 20) not in serie.datas  # sábado
    janela = calcular_janela(serie, retornos_por_data(serie), ancora=date(2026, 6, 20), de=1, ate=3)
    # série contra ela mesma: AR = 0 em todo dia — o que se testa é o calendário
    assert janela is not None
    assert janela.car == pytest.approx(0.0)
    assert janela.dias == 3 and janela.parcial is False


def test_janela_parcial_no_fim_da_serie_e_evento_fora_dela() -> None:
    from signals.estudo_evento import calcular_janela, retornos_por_data

    serie = _serie_fixture()
    retornos = retornos_por_data(serie)
    parcial = calcular_janela(serie, retornos, ancora=date(2026, 7, 3), de=1, ate=5)
    assert parcial is not None
    assert parcial.dias == 1 and parcial.parcial is True  # só 06/07 existe após 03/07

    assert calcular_janela(serie, retornos, ancora=date(2026, 8, 1), de=1, ate=5) is None


def test_escolha_de_classe_por_liquidez() -> None:
    from signals.estudo_evento import Serie, escolher_simbolo

    dias = [date(2026, 1, 5), date(2026, 1, 6), date(2026, 1, 7)]
    precos = [Decimal("10"), Decimal("11"), Decimal("12")]
    ilíquida = Serie(datas=dias, fechamentos=precos, volumes=[100, 200, 100])
    liquida = Serie(datas=dias, fechamentos=precos, volumes=[9000, 11000, 10000])
    assert escolher_simbolo({"BBDC3": ilíquida, "BBDC4": liquida}) == "BBDC4"


def test_estudo_integrado_fr_material_com_series_reais(banco: sa.Engine) -> None:
    """FR material da Petrobras em 17/06 + séries reais idênticas (PETR4 e
    IBOV da mesma fixture) → o evento entra, CAR ≡ 0, janela longa parcial."""
    from extraction.fato_relevante import SCHEMA_TYPE_FR, SCHEMA_VERSAO_FR
    from extraction.fato_relevante import versao_pipeline as versao_pipeline_fr
    from extraction.schemas import ExtracaoFatoRelevante, Materialidade, Trecho
    from ingestion.carga_precos import executar_carga_precos
    from signals.estudo_evento import executar_estudo

    payload = _payload()

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=payload)

    executar_carga_precos(
        banco,
        cliente=httpx.Client(transport=httpx.MockTransport(handler)),
        simbolos=["PETR4", "^BVSP"],
        pausa_seg=0.0,
    )
    with Session(banco) as sessao, sessao.begin():
        from core.models import Company, Document, Extraction

        company = (
            sessao.execute(sa.select(Company).where(Company.nome_pregao.ilike("%PETR%")))
            .scalars()
            .first()
        )
        assert company is not None
        doc = Document(
            company_id=company.id,
            protocolo_enet=930001,
            categoria="Fato Relevante",
            data_entrega=datetime(2026, 6, 17, 12, 0, tzinfo=UTC),
            versao=1,
            link_download="https://www.rad.cvm.gov.br/doc?p=930001",
            status="extraido",
        )
        sessao.add(doc)
        sessao.flush()
        extracao = ExtracaoFatoRelevante(
            tipo_evento="ma",
            resumo="Aquisição de participação societária relevante.",
            materialidade=Materialidade(nivel="alta", justificativa="porte relevante"),
            entidades=["Contraparte S.A."],
            trecho_chave=Trecho(texto="celebrou contrato de compra e venda", pagina=1),
        )
        sessao.add(
            Extraction(
                document_id=doc.id,
                schema_type=SCHEMA_TYPE_FR,
                schema_versao=SCHEMA_VERSAO_FR,
                versao_pipeline=versao_pipeline_fr("claude-sonnet-5"),
                passada=1,
                payload=extracao.model_dump(mode="json"),
                divergencia=False,
                criado_em=datetime.now(tz=UTC),
            )
        )

    relatorio = executar_estudo(banco)
    (linha,) = relatorio.linhas
    assert linha.tipo == "fato_relevante_material"
    assert linha.simbolo == "PETR4"
    assert linha.ancora == date(2026, 6, 17)
    curta = linha.janelas["+1..+5"]
    assert curta is not None and curta.car == pytest.approx(0.0) and curta.parcial is False
    longa = linha.janelas["+1..+60"]
    assert longa is not None and longa.parcial is True  # a série da fixture tem 15 pregões


def test_insider_dedup_por_empresa_e_ancora_nao_infla_o_n(banco: sa.Engine) -> None:
    """gap-2-2: duas vendas relevantes no MESMO mês/empresa (Diretoria + Conselho)
    partilham a data de entrega -> a MESMA medição de CAR (função pura de série +
    âncora). O estudo conta UM evento, não dois — senão o N do maior peso do
    placar (insider) infla com medições idênticas duplicadas."""
    from datetime import UTC as _UTC
    from datetime import datetime as _dt

    from alerts.gerar_alertas import versoes_padrao
    from core.config import Settings
    from core.models import Company, InsiderMove
    from signals.estudo_evento import _eventos_dos_sinais

    mes = date(2026, 3, 1)
    entrega = date(2026, 4, 10)
    with Session(banco) as sessao, sessao.begin():
        emp = sessao.execute(sa.select(Company).order_by(Company.id)).scalars().first()
        assert emp is not None
        for cargo, venda in (
            ("Diretor ou Vinculado", "2500"),
            ("Conselho de Administração ou Vinculado", "3000"),
        ):
            for tipo, qtd in (("Saldo Inicial", "10000"), ("Venda à vista", venda)):
                sessao.add(
                    InsiderMove(
                        company_id=emp.id,
                        data_referencia=mes,
                        versao=1,
                        data_entrega=entrega,
                        tipo_cargo=cargo,
                        tipo_movimentacao=tipo,
                        tipo_operacao=None,
                        tipo_ativo="Ações",
                        caracteristica="ON",
                        quantidade=Decimal(qtd),
                        hash_linha=f"g22-{cargo}-{tipo}",
                        criado_em=_dt.now(tz=_UTC),
                    )
                )
    with Session(banco) as sessao:
        eventos, _contagem = _eventos_dos_sinais(
            sessao, versoes_padrao(Settings().extraction_modelo)
        )
    insiders = [e for e in eventos if e.tipo == "insider_venda_relevante"]
    assert len(insiders) == 1  # antes: 2 (mesma medição de CAR contada 2x)


def test_render_inclui_significancia_e_destaque_20_vs_60() -> None:
    """Render em memória (sem banco): colunas IC95%/p sinal por grupo, seção
    'Destaque +1..+20 vs +1..+60' e nota de honestidade descrevendo o método.
    p conferido à mão: 5 negativos em 5 → 0,0625 (exibido 0,062); 2 em 5 → 1,0."""
    from signals.estudo_evento import (
        JANELAS,
        Janela,
        LinhaEstudo,
        Relatorio,
        render_relatorio,
        rotulo_janela,
    )

    def _janela(de: int, ate: int, car: float) -> Janela:
        return Janela(de=de, ate=ate, car=car, dias=ate - de + 1, parcial=False)

    cars_20 = [-0.01, -0.02, -0.03, -0.04, -0.05]  # mediana -3,00%, p 0,0625
    cars_60 = [0.01, 0.02, -0.01, 0.03, -0.02]  # 2 neg em 5 → p 1,0
    linhas = [
        LinhaEstudo(
            "insider_venda_relevante",
            "regua-v0",
            9512,
            "PETROBRAS",
            "PETR4",
            date(2026, 1, 5),
            {
                rotulo_janela(de, ate): _janela(de, ate, cars_20[i] if ate == 20 else cars_60[i])
                for de, ate in JANELAS
            },
            None,
        )
        for i in range(5)
    ]
    texto = render_relatorio(Relatorio(linhas=linhas, excluidos={}))

    assert "| IC95% mediana (bootstrap) |" in texto
    assert "| p sinal |" in texto
    linha_20 = next(li for li in texto.splitlines() if li.startswith("| +1..+20 |"))
    assert "-3,00%" in linha_20 and "| 0,062 |" in linha_20 and "[-" in linha_20
    linha_60 = next(li for li in texto.splitlines() if li.startswith("| +1..+60 |"))
    assert "| 1,000 |" in linha_60

    assert "## Destaque: +1..+20 vs +1..+60" in texto
    destaque = texto.split("## Destaque: +1..+20 vs +1..+60")[1].split("##")[0]
    assert destaque.count("insider_venda_relevante · regua-v0") == 2  # uma linha por janela

    assert "não há" not in texto  # a nota antiga ("não há teste de significância") saiu
    assert "teste de sinal exato" in texto and "bootstrap" in texto
    assert "look-ahead" in texto  # o caveat da régua permanece
