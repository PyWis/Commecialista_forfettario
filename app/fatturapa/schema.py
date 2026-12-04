"""Validazione con lo schema XSD ufficiale FatturaPA v1.2.2 (scaricato da fatturapa.gov.it)."""
from functools import lru_cache
from pathlib import Path

from lxml import etree

CARTELLA = Path(__file__).parent / "xsd"


def parser_sicuro() -> etree.XMLParser:
    """Nessuna entità esterna, nessun accesso di rete, nessun DTD: protegge da XXE e 'billion laughs'."""
    return etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False, huge_tree=False,
                           remove_blank_text=False)


@lru_cache(maxsize=1)
def _schema() -> etree.XMLSchema:
    doc = etree.parse(str(CARTELLA / "FatturaPA_v1.2.2.xsd"), etree.XMLParser(no_network=True, load_dtd=False))
    return etree.XMLSchema(doc)


def valida(xml: bytes) -> list[str]:
    """Errori di validazione (lista vuota se il file è conforme allo schema)."""
    try:
        doc = etree.fromstring(xml, parser_sicuro())
    except etree.XMLSyntaxError as e:
        return [f"XML non leggibile: {e}"]
    s = _schema()
    if s.validate(doc):
        return []
    return [f"riga {e.line}: {e.message}" for e in s.error_log][:20]
