"""Fattura elettronica (formato FatturaPA 1.2.2, tracciato FPR12 tra privati).

- genera.py     XML di una fattura emessa da un forfettario (RF19, N2.2, bollo, rivalsa INPS)
- leggi.py      lettura di XML, .p7m firmati e archivi ZIP (fatture emesse e ricevute)
- notifiche.py  ricevute dello SDI (consegna, scarto, mancata consegna, esito, decorrenza termini)
- schema.py     validazione con lo schema XSD ufficiale (copia locale in xsd/)
- sdi.py        invio allo SDI tramite un fornitore intermediario (adattatori)
"""
NS = "http://ivaservizi.agenziaentrate.gov.it/docs/xsd/fatture/v1.2"
