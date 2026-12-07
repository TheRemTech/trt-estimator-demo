/* Older phone page. The field screen is the Home Screen Jobs app. Nothing is emailed. */
(function () {
  var params = new URLSearchParams(location.search);
  var demo = params.get("demo") === "1";
  var state = {
    section: params.get("section") || "home",
    job_key: params.get("job_key") || (demo ? "Sample_100-Example-St" : ""),
    year: params.get("year") || (demo ? "2026" : ""),
    work: params.get("work") || (demo ? "kitchen" : ""),
    name: params.get("name") || (demo ? "Lee · 10 Main" : ""),
    online: navigator.onLine,
    waiting: 0,
  };

  var main = document.getElementById("main");
  var statusEl = document.getElementById("status");

  function clientId() {
    if (window.crypto && crypto.randomUUID) {
      return crypto.randomUUID().replace(/-/g, "");
    }
    return "phone" + Date.now().toString(16) + Math.random().toString(16).slice(2, 10);
  }

  function esc(text) {
    return String(text || "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function setStatus() {
    var where = state.online ? "Signal is on." : "No signal.";
    var hold = state.waiting
      ? " " + state.waiting + " saved on this phone. This page does not file them. Use the Jobs icon on the phone home screen."
      : "";
    statusEl.textContent = where + hold;
  }

  function refreshCount() {
    if (!window.TRTQueue || !window.indexedDB) {
      setStatus();
      return;
    }
    TRTQueue.allItems()
      .then(function (items) {
        state.waiting = items.filter(function (item) {
          return !state.job_key || item.job_key === state.job_key;
        }).length;
        setStatus();
      })
      .catch(function () {
        setStatus();
      });
  }

  function queue(kind, body) {
    var item = {
      client_id: clientId(),
      job_key: state.job_key,
      year: state.year,
      work: state.work,
      kind: kind,
      body: body,
      created_at: new Date().toISOString(),
    };
    return TRTQueue.putItem(item).then(function () {
      refreshCount();
      return item;
    });
  }

  function paintHeader() {
    var who = state.name || state.job_key || "Job not chosen";
    document.getElementById("job-name").textContent = who;
    document.getElementById("job-work").textContent = state.work
      ? state.work + (state.year ? " · " + state.year : "")
      : "";
    document.querySelectorAll("nav button").forEach(function (btn) {
      var on = btn.getAttribute("data-section") === state.section;
      btn.setAttribute("aria-current", on ? "page" : "false");
    });
  }

  function receiptsHref() {
    var q = new URLSearchParams();
    q.set("page", "Receipts");
    if (state.job_key) q.set("job_key", state.job_key);
    if (state.year) q.set("year", state.year);
    if (state.work) q.set("work", state.work);
    return "/?" + q.toString();
  }

  function receiptsOn() {
    var flag = params.get("receipts");
    return flag === "1" || flag === "true" || flag === "on";
  }

  function homeHtml() {
    var receipts = receiptsOn()
      ? '<a class="tap" id="receipts" href="' + esc(receiptsHref()) + '">Receipts for this job</a>'
      : "";
    return (
      '<div class="stack">' +
      '<button type="button" class="tap" data-go="photo">Photo log <span>Snap</span></button>' +
      '<button type="button" class="tap" data-go="punch">Punch list <span>Notes</span></button>' +
      '<button type="button" class="tap" data-go="change">Change order <span>Sign</span></button>' +
      '<button type="button" class="tap" data-go="money">Estimate and deposit <span>Pay</span></button>' +
      receipts +
      '<p class="muted">Credit card deposits add 3%. Debit, bank transfer, and check do not. The fee is on screen before a pay link.</p>' +
      "</div>"
    );
  }

  function photoHtml() {
    return (
      '<button type="button" class="ghost" data-go="home">All sections</button>' +
      '<div class="card">' +
      '<label for="caption">Caption</label>' +
      '<input id="caption" type="text" maxlength="500" placeholder="Sink wall, before demo">' +
      '<div class="stack" style="margin-top:12px">' +
      '<label class="tap file-btn">Snap or upload<input id="photo" type="file" accept="image/*" capture="environment"></label>' +
      '<p class="muted" id="photo-msg">This page does not file photos. Use the Jobs icon on the phone home screen.</p>' +
      "</div></div>"
    );
  }

  function punchHtml() {
    return (
      '<button type="button" class="ghost" data-go="home">All sections</button>' +
      '<div class="card">' +
      '<label for="punch">Punch note</label>' +
      '<textarea id="punch" maxlength="2000" placeholder="Touch-up the casing"></textarea>' +
      '<label for="due">Due, optional</label>' +
      '<input id="due" type="text" inputmode="numeric" placeholder="YYYY-MM-DD">' +
      '<div class="stack" style="margin-top:12px">' +
      '<button type="button" class="primary" id="save-punch">Save punch note</button>' +
      "</div></div>"
    );
  }

  function changeHtml() {
    return (
      '<button type="button" class="ghost" data-go="home">All sections</button>' +
      '<div class="card">' +
      '<label for="co-desc">What changed</label>' +
      '<textarea id="co-desc" maxlength="2000" placeholder="Add a valve and an access panel"></textarea>' +
      '<label for="co-amt">Amount, optional</label>' +
      '<input id="co-amt" type="text" inputmode="decimal" placeholder="150.00">' +
      '<label>Sign with your finger</label>' +
      '<canvas id="sign" width="1000" height="360"></canvas>' +
      '<div class="stack" style="margin-top:12px">' +
      '<button type="button" class="tap" id="clear-sign">Clear signature</button>' +
      '<button type="button" class="primary" id="save-co">Save signed change order</button>' +
      '<p class="muted">Stores a signed PDF, a PNG, and a JSON file in this job.</p>' +
      "</div></div>"
    );
  }

  function moneyHtml() {
    return (
      '<button type="button" class="ghost" data-go="home">All sections</button>' +
      '<div class="card">' +
      '<label for="est-desc">Quick estimate</label>' +
      '<textarea id="est-desc" maxlength="2000" placeholder="What you are pricing"></textarea>' +
      '<label for="est-amt">Your amount</label>' +
      '<input id="est-amt" type="text" inputmode="decimal" placeholder="4500.00">' +
      '<p class="muted">Typed here. Not a rate-card price.</p>' +
      '<button type="button" class="primary" id="save-est">Save estimate</button>' +
      "</div>" +
      '<div class="card" style="margin-top:12px">' +
      '<label for="dep-amt">Deposit</label>' +
      '<input id="dep-amt" type="text" inputmode="decimal" placeholder="500.00">' +
      '<div class="fee" id="fee">' +
      '<p>Enter the deposit. The credit card fee shows here before a pay link.</p>' +
      "</div>" +
      '<button type="button" class="primary" id="save-dep" disabled>Queue deposit</button>' +
      '<p class="muted">Pay links stay off until a Stripe test key is set. You copy the link yourself.</p>' +
      "</div>"
    );
  }

  function render() {
    paintHeader();
    var html = homeHtml();
    if (state.section === "photo") html = photoHtml();
    if (state.section === "punch") html = punchHtml();
    if (state.section === "change") html = changeHtml();
    if (state.section === "money") html = moneyHtml();
    main.innerHTML = html;
    bind();
  }

  function go(section) {
    state.section = section;
    render();
  }

  function bind() {
    main.querySelectorAll("[data-go]").forEach(function (el) {
      el.addEventListener("click", function () {
        go(el.getAttribute("data-go"));
      });
    });
    var photo = document.getElementById("photo");
    if (photo) photo.addEventListener("change", onPhoto);
    var punch = document.getElementById("save-punch");
    if (punch) punch.addEventListener("click", onPunch);
    var canvas = document.getElementById("sign");
    if (canvas) hookCanvas(canvas);
    var clear = document.getElementById("clear-sign");
    if (clear) {
      clear.addEventListener("click", function () {
        var c = document.getElementById("sign");
        c.getContext("2d").clearRect(0, 0, c.width, c.height);
      });
    }
    var co = document.getElementById("save-co");
    if (co) co.addEventListener("click", onChange);
    var est = document.getElementById("save-est");
    if (est) est.addEventListener("click", onEstimate);
    var dep = document.getElementById("dep-amt");
    if (dep) {
      dep.addEventListener("input", paintFee);
      paintFee();
    }
    var saveDep = document.getElementById("save-dep");
    if (saveDep) saveDep.addEventListener("click", onDeposit);
    if (demo && state.section === "money") {
      var prefill = document.getElementById("dep-amt");
      if (prefill && !prefill.value) {
        prefill.value = "500.00";
        paintFee();
      }
    }
  }

  function paintFee() {
    var input = document.getElementById("dep-amt");
    var box = document.getElementById("fee");
    var btn = document.getElementById("save-dep");
    if (!input || !box || !btn) return;
    var cents = TRTQueue.dollarsToCents(input.value);
    if (cents == null) {
      box.innerHTML = "<p>Enter the deposit. The credit card fee shows here before a pay link.</p>";
      btn.disabled = true;
      return;
    }
    var fee = TRTQueue.cardFeeCents(cents);
    box.innerHTML =
      "<p>Deposit <strong>$" + TRTQueue.money(cents) + "</strong></p>" +
      "<p>Credit card fee, 3% <strong>$" + TRTQueue.money(fee) + "</strong></p>" +
      "<p>Card total <strong>$" + TRTQueue.money(cents + fee) + "</strong></p>" +
      "<p>Debit, bank transfer (ACH), or check <strong>$" + TRTQueue.money(cents) + "</strong></p>" +
      "<p>Credit card payments include a processing fee of 3%. No fee on debit cards, bank transfer (ACH), or check. The fee will not exceed the card processing cost.</p>";
    btn.disabled = false;
  }

  function needJob() {
    if (state.job_key && state.work && state.year) return true;
    statusEl.textContent = "This page needs a job, year, and work in the address. The field screen is the Jobs icon on the phone home screen.";
    return false;
  }

  function fileToJpeg(file) {
    return new Promise(function (resolve, reject) {
      var img = new Image();
      var url = URL.createObjectURL(file);
      img.onload = function () {
        var scale = Math.min(1, 1600 / Math.max(img.width, img.height));
        var canvas = document.createElement("canvas");
        canvas.width = Math.max(1, Math.round(img.width * scale));
        canvas.height = Math.max(1, Math.round(img.height * scale));
        canvas.getContext("2d").drawImage(img, 0, 0, canvas.width, canvas.height);
        URL.revokeObjectURL(url);
        resolve(canvas.toDataURL("image/jpeg", 0.7));
      };
      img.onerror = function () {
        URL.revokeObjectURL(url);
        reject(new Error("photo"));
      };
      img.src = url;
    });
  }

  function onPhoto() {
    if (!needJob()) return;
    var input = document.getElementById("photo");
    var file = input.files && input.files[0];
    if (!file) return;
    var caption = document.getElementById("caption").value;
    fileToJpeg(file)
      .then(function (dataUrl) {
        return queue("photo", { caption: caption, image_b64: dataUrl });
      })
      .then(function () {
        document.getElementById("photo-msg").textContent = "Photo saved on this phone.";
        input.value = "";
      })
      .catch(function () {
        document.getElementById("photo-msg").textContent = "That photo could not be saved on this phone.";
      });
  }

  function onPunch() {
    if (!needJob()) return;
    var text = document.getElementById("punch").value.trim();
    if (!text) return;
    queue("punch", {
      text: text,
      due_on: document.getElementById("due").value.trim(),
    }).then(function () {
      document.getElementById("punch").value = "";
      document.getElementById("due").value = "";
    });
  }

  function canvasUsed(canvas) {
    var data = canvas.getContext("2d").getImageData(0, 0, canvas.width, canvas.height).data;
    for (var i = 3; i < data.length; i += 4) {
      if (data[i] !== 0) return true;
    }
    return false;
  }

  function hookCanvas(canvas) {
    var ctx = canvas.getContext("2d");
    ctx.lineWidth = 4;
    ctx.lineCap = "round";
    ctx.strokeStyle = "#1C1B19";
    var drawing = false;
    function pos(ev) {
      var rect = canvas.getBoundingClientRect();
      var src = ev.touches ? ev.touches[0] : ev;
      return {
        x: ((src.clientX - rect.left) / rect.width) * canvas.width,
        y: ((src.clientY - rect.top) / rect.height) * canvas.height,
      };
    }
    function start(ev) {
      drawing = true;
      var p = pos(ev);
      ctx.beginPath();
      ctx.moveTo(p.x, p.y);
      ev.preventDefault();
    }
    function move(ev) {
      if (!drawing) return;
      var p = pos(ev);
      ctx.lineTo(p.x, p.y);
      ctx.stroke();
      ev.preventDefault();
    }
    function end() {
      drawing = false;
    }
    canvas.addEventListener("pointerdown", start);
    canvas.addEventListener("pointermove", move);
    canvas.addEventListener("pointerup", end);
    canvas.addEventListener("pointerleave", end);
  }

  function onChange() {
    if (!needJob()) return;
    var canvas = document.getElementById("sign");
    var description = document.getElementById("co-desc").value.trim();
    if (!description || !canvasUsed(canvas)) {
      statusEl.textContent = "Enter what changed and sign with your finger.";
      return;
    }
    queue("change_order", {
      description: description,
      amount: document.getElementById("co-amt").value.trim(),
      signature_png_b64: canvas.toDataURL("image/png"),
    }).then(function () {
      statusEl.textContent = "Change order saved on this phone.";
    });
  }

  function onEstimate() {
    if (!needJob()) return;
    var description = document.getElementById("est-desc").value.trim();
    var amount = document.getElementById("est-amt").value.trim();
    if (!description || TRTQueue.dollarsToCents(amount) == null) {
      statusEl.textContent = "Enter the estimate and your amount.";
      return;
    }
    queue("estimate", { description: description, amount: amount }).then(function () {
      statusEl.textContent = "Estimate saved on this phone.";
    });
  }

  function onDeposit() {
    if (!needJob()) return;
    var amount = document.getElementById("dep-amt").value.trim();
    if (TRTQueue.dollarsToCents(amount) == null) return;
    queue("deposit", { amount: amount, fee_shown: true }).then(function () {
      statusEl.textContent = "Deposit saved on this phone. The fee was on screen. Nothing was emailed.";
    });
  }

  document.querySelectorAll("nav button").forEach(function (btn) {
    btn.addEventListener("click", function () {
      go(btn.getAttribute("data-section"));
    });
  });

  window.addEventListener("online", function () {
    state.online = true;
    setStatus();
  });
  window.addEventListener("offline", function () {
    state.online = false;
    setStatus();
  });

  if ("serviceWorker" in navigator && location.protocol !== "file:") {
    navigator.serviceWorker.register("./sw.js").catch(function () {});
  }

  render();
  refreshCount();
})();
