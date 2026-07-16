"""Etapa 10, ciclo 10.2 — painel admin mínimo da fila de revisão (§7.6).

Testes herméticos com TestClient (starlette sobre httpx — zero uvicorn/rede).
Regras duras: transição válida SÓ pendente_revisao→{aprovado, morto}; trecho
de documento externo é sempre escapado (XSS real: o conteúdo vem da CVM/RI).
"""

from datetime import UTC, datetime

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session

from core.models import Alert

pytestmark = pytest.mark.integration


def _alerta(**kwargs: object) -> Alert:
    base: dict[str, object] = {
        "company_id": 1,
        "tipo": "red_flag_nova",
        "severidade": "media_alta",
        "titulo": "Fator de risco novo no FRE — teste",
        "corpo": "Corpo do alerta com contexto longitudinal.",
        "evidencias": [
            {
                "rotulo": "FRE 2025, seção 4.1",
                "trecho": "riscos cibernéticos podem afetar as operações",
                "link": "https://www.rad.cvm.gov.br/ENET/frmDownloadDocumento.aspx?x=1",
                "pagina": None,
                "timestamp_inicio_seg": None,
            }
        ],
        "referencia": "ref-painel",
        "status": "pendente_revisao",
        "detalhe": None,
        "data_evento": None,
        "criado_em": datetime.now(tz=UTC),
        "versao_pipeline": "alertas-v1",
    }
    base.update(kwargs)
    return Alert(**base)


def _cliente(banco: sa.Engine) -> object:
    from fastapi.testclient import TestClient

    from alerts.painel import criar_painel

    return TestClient(criar_painel(banco, revisor="beny"))


def _status(banco: sa.Engine, alerta_id: int) -> tuple[str, str | None]:
    with Session(banco) as sessao:
        alerta = sessao.get(Alert, alerta_id)
        assert alerta is not None
        return alerta.status, alerta.revisado_por


def test_painel_lista_pendentes_com_evidencias_e_escapa_html(banco: sa.Engine) -> None:
    """Lista só pendentes (com título, corpo, evidência e link clicável);
    trecho vindo de documento externo sai ESCAPADO (autoescape Jinja)."""
    with Session(banco) as sessao, sessao.begin():
        sessao.add(
            _alerta(
                referencia="xss",
                evidencias=[
                    {
                        "rotulo": "FRE 2025",
                        "trecho": "<script>alert('xss')</script> risco novo",
                        "link": "https://www.rad.cvm.gov.br/doc?x=2",
                        "pagina": 3,
                        "timestamp_inicio_seg": None,
                    }
                ],
            )
        )
        sessao.add(_alerta(referencia="ja-aprovado", status="aprovado"))

    resposta = _cliente(banco).get("/")  # type: ignore[attr-defined]
    assert resposta.status_code == 200
    html = resposta.text
    assert "Fator de risco novo no FRE — teste" in html
    assert "&lt;script&gt;alert(&#39;xss&#39;)&lt;/script&gt;" in html
    assert "<script>alert(" not in html
    assert 'href="https://www.rad.cvm.gov.br/doc?x=2"' in html
    assert "ja-aprovado" not in html  # aprovado não aparece na fila


def test_painel_aprovar_e_matar_transicionam_e_transicao_invalida_e_noop(
    banco: sa.Engine,
) -> None:
    """pendente→aprovado e pendente→morto com revisado_por/em; qualquer POST
    sobre alerta que já saiu de pendente é no-op (duplo clique inofensivo)."""
    with Session(banco) as sessao, sessao.begin():
        a1 = _alerta(referencia="r1")
        a2 = _alerta(referencia="r2")
        sessao.add_all([a1, a2])
        sessao.flush()
        id1, id2 = a1.id, a2.id

    cliente = _cliente(banco)
    resposta = cliente.post(f"/alertas/{id1}/aprovar", follow_redirects=False)  # type: ignore[attr-defined]
    assert resposta.status_code == 303
    assert _status(banco, id1) == ("aprovado", "beny")
    with Session(banco) as sessao:
        alerta = sessao.get(Alert, id1)
        assert alerta is not None and alerta.revisado_em is not None

    cliente.post(f"/alertas/{id2}/matar", follow_redirects=False)  # type: ignore[attr-defined]
    assert _status(banco, id2) == ("morto", "beny")

    # transições inválidas: aprovado não vira morto, morto não vira aprovado
    cliente.post(f"/alertas/{id1}/matar", follow_redirects=False)  # type: ignore[attr-defined]
    assert _status(banco, id1)[0] == "aprovado"
    cliente.post(f"/alertas/{id2}/aprovar", follow_redirects=False)  # type: ignore[attr-defined]
    assert _status(banco, id2)[0] == "morto"


def test_painel_acao_em_lote_mata_selecionados(banco: sa.Engine) -> None:
    """Ação em lote (essencial para triar janela --desde): mata/aprova só os
    selecionados; os demais ficam pendentes."""
    with Session(banco) as sessao, sessao.begin():
        alertas = [_alerta(referencia=f"lote-{i}") for i in range(3)]
        sessao.add_all(alertas)
        sessao.flush()
        ids = [a.id for a in alertas]

    cliente = _cliente(banco)
    resposta = cliente.post(  # type: ignore[attr-defined]
        "/alertas/lote",
        data={"acao": "matar", "ids": [str(ids[0]), str(ids[1])]},
        follow_redirects=False,
    )
    assert resposta.status_code == 303
    assert _status(banco, ids[0])[0] == "morto"
    assert _status(banco, ids[1])[0] == "morto"
    assert _status(banco, ids[2])[0] == "pendente_revisao"

    cliente.post(  # type: ignore[attr-defined]
        "/alertas/lote", data={"acao": "aprovar", "ids": [str(ids[2])]}, follow_redirects=False
    )
    assert _status(banco, ids[2]) == ("aprovado", "beny")
