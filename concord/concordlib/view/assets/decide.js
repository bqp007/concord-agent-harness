(function () {
  "use strict";
  // The page script of the control page (served at /assets/decide.js). Preview posts the proposal and swaps in the
  // answer's impact preview as nodes; Commit sends the previewed proposal with the preview's sequence and key. Every
  // text it shows is plain text (textContent).
  var form = document.getElementById("decide");
  if (!form) {
    return;
  }
  var previewUrl = form.getAttribute("data-preview");
  var commitUrl = form.getAttribute("data-commit");
  var previewBtn = document.getElementById("preview-btn");
  var commitBtn = document.getElementById("commit-btn");
  var result = document.getElementById("result");
  var previewed = null;
  var pending = null;
  var lost = null;

  function value(id) {
    var el = document.getElementById(id);
    return el ? el.value : "";
  }

  function proposal() {
    var checked = form.querySelector("input[name=kind]:checked");
    var kind = checked ? checked.value : "amend";
    var p = {kind: kind, assignment: value("assignment"), text: value("text")};
    if (kind === "amend") {
      var files = value("files").split(",").map(function (s) {
        return s.trim();
      }).filter(function (s) {
        return s !== "";
      });
      if (files.length) {
        p.scope = {files: files};
      }
    } else if (kind === "hold") {
      p.release_condition = value("release_condition");
    } else if (kind === "release") {
      p.hold = value("hold");
      var sel = document.getElementById("hold");
      var opt = sel ? sel.options[sel.selectedIndex] : null;
      if (opt && opt.hasAttribute("data-assignment")) {
        p.assignment = opt.getAttribute("data-assignment");
      }
    }
    return p;
  }

  function post(url, text) {
    return fetch(url, {
      method: "POST",
      credentials: "same-origin",
      cache: "no-store",
      headers: {"Content-Type": "application/json", "X-Concord-Govern": "1"},
      body: text
    });
  }

  function say(message, link) {
    while (result.firstChild) {
      result.removeChild(result.firstChild);
    }
    var p = document.createElement("p");
    p.textContent = message;
    result.appendChild(p);
    if (link) {
      var a = document.createElement("a");
      a.setAttribute("href", link);
      a.textContent = "Open the decision page";
      result.appendChild(a);
    }
  }

  previewBtn.addEventListener("click", function () {
    var text = JSON.stringify(proposal());
    commitBtn.disabled = true;
    post(previewUrl, text).then(function (res) {
      return res.text().then(function (body) {
        if (!res.ok) {
          say("The preview failed: HTTP " + res.status + " " + body);
          return;
        }
        var doc = new DOMParser().parseFromString(body, "text/html");
        var fresh = doc.getElementById("preview");
        var current = document.getElementById("preview");
        if (!fresh || !current) {
          say("The preview failed: the answer holds no preview.");
          return;
        }
        current.replaceWith(document.importNode(fresh, true));
        previewed = text;
        pending = null;
        commitBtn.disabled = document.getElementById("preview").getAttribute("data-ready") !== "yes";
      });
    }).catch(function () {
      say("No answer from the server; nothing was previewed.");
    });
  });

  function changed() {
    if (previewed !== null && JSON.stringify(proposal()) !== previewed) {
      commitBtn.disabled = true;
    }
  }

  form.addEventListener("input", changed);
  form.addEventListener("change", changed);
  form.addEventListener("submit", function (event) {
    event.preventDefault();
  });

  commitBtn.addEventListener("click", function () {
    if (previewed === null || JSON.stringify(proposal()) !== previewed) {
      commitBtn.disabled = true;
      say("The form changed since the preview; preview again.");
      return;
    }
    if (pending === null) {
      var body = JSON.parse(previewed);
      var shown = document.getElementById("preview");
      body.expected_seq = Number(shown.getAttribute("data-expected-seq"));
      // After a commit that got no answer, the same proposal keeps that commit's key even through a new preview:
      // if the lost commit landed, the backend answers duplicate instead of recording the decision twice.
      body.key = lost !== null && lost.text === previewed ? lost.key : shown.getAttribute("data-key");
      pending = JSON.stringify(body);
    }
    var sent = {text: previewed, key: JSON.parse(pending).key};
    commitBtn.disabled = true;
    post(commitUrl, pending).then(function (res) {
      return res.text().then(function (text) {
        var answer = null;
        try {
          answer = JSON.parse(text);
        } catch (err) {
          answer = null;
        }
        if (answer && typeof answer === "object" && typeof answer.status === "string") {
          say(typeof answer.message === "string" ? answer.message : "Answer: " + answer.status,
              typeof answer.link === "string" ? answer.link : null);
          lost = null;
        } else {
          say("The server refused the request: HTTP " + res.status + " " + text);
        }
        previewed = null;
        pending = null;
      });
    }).catch(function () {
      lost = sent;
      commitBtn.disabled = false;
      say("No answer from the server. Commit again, or a new preview of the same proposal, keeps the same key, so " +
          "it cannot commit twice.");
    });
  });
})();
