/* Piccoli miglioramenti progressivi: l'app funziona anche senza JavaScript. */
(function () {
  "use strict";

  // Pulsanti distruttivi: primo clic arma, secondo clic conferma (come nell'app originale)
  document.querySelectorAll("button[data-conferma]").forEach(function (b) {
    var testo = b.textContent;
    b.addEventListener("click", function (e) {
      if (b.dataset.armato) return;
      e.preventDefault();
      b.dataset.armato = "1";
      b.textContent = b.dataset.conferma;
      setTimeout(function () { delete b.dataset.armato; b.textContent = testo; }, 3500);
    });
  });

  // Campi visibili solo per alcuni tipi di cliente (data-tipi="it estero")
  var tipo = document.getElementById("tipo");
  function aggiornaTipo() {
    document.querySelectorAll("[data-tipi]").forEach(function (n) {
      n.hidden = n.dataset.tipi.split(" ").indexOf(tipo.value) < 0;
    });
  }
  if (tipo) { tipo.addEventListener("change", aggiornaTipo); aggiornaTipo(); }

  // Data incasso visibile solo se la fattura è già stata pagata
  var inc = document.getElementById("incassata");
  if (inc) {
    var wrap = document.getElementById("wrap-data_incasso");
    var upd = function () { if (wrap) wrap.hidden = !inc.checked; };
    inc.addEventListener("change", upd); upd();
  }

  // Valore dello slider del completamento
  document.querySelectorAll("input[type=range][data-out]").forEach(function (r) {
    var out = document.getElementById(r.dataset.out);
    var upd = function () { out.textContent = r.value + "%"; };
    r.addEventListener("input", upd); upd();
  });

  document.querySelectorAll("[data-stampa]").forEach(function (b) {
    b.addEventListener("click", function () { window.print(); });
  });

  // Invio automatico dei filtri <select data-auto>
  document.querySelectorAll("select[data-auto]").forEach(function (s) {
    s.addEventListener("change", function () { s.form.submit(); });
  });
})();
