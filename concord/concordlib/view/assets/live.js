(function () {
  "use strict";
  // The page script of the live view (served at /assets/live.js). It polls /state; when the version moves it fetches
  // the page and swaps its main part and its banner for the parts it parsed, as nodes, keeping the flow map's zoom,
  // scroll and open drawer; between versions it updates the observed and elapsed texts and the progress bars. No swap
  // happens while an answer box holds text, has focus or waits for the server (body[data-paused]). An answer box
  // previews the owner's words through step B's preview route and sends them with the preview's sequence and key.
  // Every text it sets is plain text (textContent).
  var version = Number(document.body.getAttribute("data-version") || "0");
  var pollMs = Number(document.body.getAttribute("data-poll-ms")) || 2000;

  function fmt(epoch) {
    return new Date(epoch * 1000).toISOString().slice(0, 19).replace("T", " ") + " UTC";
  }

  function since(el) {
    return Math.max(0, Date.now() / 1000 - Number(el.getAttribute("data-elapsed-since")));
  }

  function elapsed(el) {
    var seconds = since(el);
    var m = Math.floor(seconds / 60);
    var s = Math.floor(seconds % 60);
    var est = el.getAttribute("data-estimate");
    el.textContent = "elapsed " + m + " min " + (s < 10 ? "0" : "") + s + " s" +
      (est ? " of " + est + " min estimated" : ", no estimate in the plan's Passes block");
  }

  function tick(state) {
    var stamps = document.querySelectorAll("[data-observed]");
    for (var i = 0; i < stamps.length; i++) {
      stamps[i].textContent = "observed at " + fmt(state.observed);
      stamps[i].setAttribute("data-observed", new Date(state.observed * 1000).toISOString().slice(0, 19) + "Z");
    }
    var probed = document.querySelector("p.live span.probed");
    if (probed) {
      probed.textContent = state.probed ? fmt(state.probed) : "not yet";
    }
    var clocks = document.querySelectorAll("span[data-elapsed-since]");
    for (var j = 0; j < clocks.length; j++) {
      elapsed(clocks[j]);
    }
    var bars = document.querySelectorAll("rect.pfg");
    for (var k = 0; k < bars.length; k++) {
      var est = Number(bars[k].getAttribute("data-estimate-min")) * 60;
      var part = est > 0 ? Math.min(1, since(bars[k]) / est) : 0;
      bars[k].setAttribute("width", String(Math.round(Number(bars[k].getAttribute("data-full")) * part)));
    }
  }

  function paused() {
    var boxes = document.querySelectorAll("form.answer");
    for (var i = 0; i < boxes.length; i++) {
      var text = boxes[i].querySelector("textarea");
      if (boxes[i].hasAttribute("data-busy") || (text && (text.value !== "" || text === document.activeElement))) {
        return true;
      }
    }
    return false;
  }

  function swap(state) {
    return fetch(location.pathname, {credentials: "same-origin", cache: "no-store"}).then(function (res) {
      if (!res.ok) {
        tick(state);
        return null;
      }
      return res.text().then(function (text) {
        var doc = new DOMParser().parseFromString(text, "text/html");
        var main = document.getElementById("main");
        var banner = document.querySelector("p.live");
        var newMain = doc.getElementById("main");
        var newBanner = doc.querySelector("p.live");
        if (!main || !banner || !newMain || !newBanner) {
          throw new Error("the page has no live parts");
        }
        if (paused()) {
          tick(state);
          return null;
        }
        var zoom = document.querySelector("input[name=zoom]:checked");
        var canvas = document.querySelector("div.canvas");
        var left = canvas ? canvas.scrollLeft : 0;
        var top = canvas ? canvas.scrollTop : 0;
        var pageX = window.scrollX;
        var pageY = window.scrollY;
        main.replaceWith(document.importNode(newMain, true));
        banner.replaceWith(document.importNode(newBanner, true));
        document.title = doc.title;
        version = Number(doc.body.getAttribute("data-version") || "0");
        document.body.setAttribute("data-version", String(version));
        var kept = zoom ? document.getElementById(zoom.id) : null;
        if (kept) {
          kept.checked = true;
        }
        canvas = document.querySelector("div.canvas");
        if (canvas) {
          canvas.scrollLeft = left;
          canvas.scrollTop = top;
        }
        // Only an open drawer is re-targeted (its :target died with the old node); the page keeps its scroll.
        var open = null;
        if (location.hash.indexOf("#d-") === 0) {
          try {
            open = document.getElementById(decodeURIComponent(location.hash.slice(1)));
          } catch (err) {
            open = null;
          }
        }
        if (open && open.matches("aside.drawer")) {
          location.replace(location.hash);
        }
        window.scrollTo(pageX, pageY);
        return null;
      });
    });
  }

  function poll() {
    fetch("/state", {credentials: "same-origin", cache: "no-store"}).then(function (res) {
      if (!res.ok) {
        throw new Error("state " + res.status);
      }
      return res.json();
    }).then(function (state) {
      var banner = document.querySelector("p.live");
      if (banner) {
        banner.removeAttribute("data-lost");
      }
      var hold = paused();
      document.body.setAttribute("data-paused", hold ? "yes" : "no");
      if (state.version !== version && !hold) {
        return swap(state);
      }
      tick(state);
      return null;
    }).catch(function () {
      var banner = document.querySelector("p.live");
      if (banner) {
        banner.setAttribute("data-lost", "yes");
      }
    }).then(function () {
      setTimeout(poll, pollMs);
    });
  }

  function post(url, body) {
    return fetch(url, {method: "POST", credentials: "same-origin", cache: "no-store",
      headers: {"Content-Type": "application/json", "X-Concord-Govern": "1"}, body: body});
  }

  function say(box, message) {
    var out = box.querySelector("p.result");
    if (out) {
      out.textContent = message;
    }
  }

  function proposal(box) {
    return JSON.stringify({kind: box.getAttribute("data-kind"), assignment: box.getAttribute("data-assignment"),
      text: box.querySelector("textarea").value});
  }

  function busy(box, request) {
    box.setAttribute("data-busy", "yes");
    return request.then(function () {
      box.removeAttribute("data-busy");
    });
  }

  function preview(box) {
    var send = box.querySelector("button.send");
    var text = proposal(box);
    send.disabled = true;
    return busy(box, post(box.getAttribute("data-preview"), text).then(function (res) {
      return res.text().then(function (body) {
        if (!res.ok) {
          say(box, "The preview failed: HTTP " + res.status + " " + body);
          return;
        }
        var fresh = new DOMParser().parseFromString(body, "text/html").getElementById("preview");
        var slot = box.querySelector("div.preview-slot");
        if (!fresh || !slot) {
          say(box, "The preview failed: the answer holds no preview.");
          return;
        }
        var shown = document.importNode(fresh, true);
        shown.removeAttribute("id");
        while (slot.firstChild) {
          slot.removeChild(slot.firstChild);
        }
        slot.appendChild(shown);
        box.previewed = text;
        box.seq = Number(fresh.getAttribute("data-expected-seq"));
        box.key = fresh.getAttribute("data-key");
        send.disabled = fresh.getAttribute("data-ready") !== "yes";
        say(box, send.disabled ? "This answer cannot be sent; see the preview." : "");
      });
    }).catch(function () {
      say(box, "No answer from the server; nothing was previewed.");
    }));
  }

  function send(box) {
    var button = box.querySelector("button.send");
    button.disabled = true;
    if (!box.previewed || proposal(box) !== box.previewed) {
      say(box, "The answer changed since the preview; preview again.");
      return null;
    }
    var body = JSON.parse(box.previewed);
    body.expected_seq = box.seq;
    // After a send that got no answer, the same words keep that send's key even through a new preview: if the lost
    // send landed, the backend answers duplicate instead of recording the decision twice.
    body.key = box.lost && box.lost.text === box.previewed ? box.lost.key : box.key;
    var sent = {text: box.previewed, key: body.key};
    return busy(box, post(box.getAttribute("data-commit"), JSON.stringify(body)).then(function (res) {
      return res.text().then(function (text) {
        var answer = null;
        try {
          answer = JSON.parse(text);
        } catch (err) {
          answer = null;
        }
        if (answer && typeof answer === "object" && typeof answer.status === "string") {
          say(box, typeof answer.message === "string" ? answer.message : "Answer: " + answer.status);
          box.lost = null;
          if (answer.status === "committed" || answer.status === "duplicate") {
            box.querySelector("textarea").value = "";
          }
        } else {
          say(box, "The server refused the request: HTTP " + res.status + " " + text);
        }
        box.previewed = null;
      });
    }).catch(function () {
      box.lost = sent;
      button.disabled = false;
      say(box, "No answer from the server. Send again, or a new preview of the same words, keeps the same key, so " +
          "it cannot record the answer twice.");
    }));
  }

  document.addEventListener("click", function (event) {
    var button = event.target.closest ? event.target.closest("form.answer button") : null;
    if (button && !button.disabled) {
      var box = button.closest("form.answer");
      if (button.classList.contains("preview")) {
        preview(box);
      } else if (button.classList.contains("send")) {
        send(box);
      }
    }
  });
  document.addEventListener("input", function (event) {
    var box = event.target.closest ? event.target.closest("form.answer") : null;
    if (box && box.previewed && proposal(box) !== box.previewed) {
      box.querySelector("button.send").disabled = true;
    }
  });
  document.addEventListener("submit", function (event) {
    if (event.target.matches && event.target.matches("form.answer")) {
      event.preventDefault();
    }
  });

  setTimeout(poll, pollMs);
})();
