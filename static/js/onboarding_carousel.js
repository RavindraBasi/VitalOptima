(function () {
  "use strict";

  var EASING = "cubic-bezier(0.22, 1, 0.36, 1)";
  var TRANSITION_SAFETY_MS = 780;
  var CLOSE_FADE_MS = 260;
  var FINISH_CELEBRATE_MS = 560;
  var VALID_MODES = { morph: true, dissolve: true, slide: true, zoom: true };

  function prefersReducedMotion(win) {
    try {
      return Boolean(
        win &&
          win.matchMedia &&
          win.matchMedia("(prefers-reduced-motion: reduce)").matches
      );
    } catch (_) {
      return false;
    }
  }

  function formatProgress(tpl, cur, total) {
    if (!tpl) {
      return "Step " + cur + " of " + total;
    }
    return tpl
      .replace("__CUR__", String(cur))
      .replace("{current}", String(cur))
      .replace("{total}", String(total));
  }

  function setButtonLabel(btn, text) {
    if (!btn || !text) {
      return;
    }
    var p = btn.querySelector("p");
    if (p) {
      p.textContent = text;
    } else {
      btn.textContent = text;
    }
  }

  function spawnConfetti(banner) {
    if (!banner) {
      return;
    }
    var existing = banner.querySelector(".vo-onb-confetti-layer");
    if (existing) {
      existing.remove();
    }
    var layer = banner.ownerDocument.createElement("div");
    layer.className = "vo-onb-confetti-layer";
    layer.setAttribute("aria-hidden", "true");
    var colors = ["#2563EB", "#06B6D4", "#8B5CF6", "#10B981", "#38BDF8", "#60A5FA"];
    for (var i = 0; i < 18; i += 1) {
      var piece = banner.ownerDocument.createElement("span");
      piece.className = "vo-onb-confetti-piece";
      var angle = (Math.PI * 2 * i) / 18 + (i % 2 === 0 ? 0.12 : -0.12);
      var dist = 42 + (i % 4) * 16;
      var tx = Math.round(Math.cos(angle) * dist);
      var ty = Math.round(Math.sin(angle) * dist * 0.72 - 10);
      var rot = (i * 47) % 360;
      piece.style.setProperty("--vo-tx", tx + "px");
      piece.style.setProperty("--vo-ty", ty + "px");
      piece.style.setProperty("--vo-rot", rot + "deg");
      piece.style.setProperty("--vo-delay", (i % 5) * 28 + "ms");
      piece.style.backgroundColor = colors[i % colors.length];
      layer.appendChild(piece);
    }
    banner.appendChild(layer);
  }

  function safeAnimate(el, keyframes, options, bucket) {
    if (!el || typeof el.animate !== "function") {
      return null;
    }
    var anim = el.animate(keyframes, options);
    if (bucket && anim) {
      bucket.push(anim);
    }
    return anim;
  }

  function measureSharedRects(panel) {
    var map = {};
    if (!panel) {
      return map;
    }
    var selectors = {
      "copy-card": '[data-morph-id="copy-card"], .vo-onb-copy-card',
      "icon-orb": '[data-morph-id="icon-orb"], .vo-onb-icon-orb',
      title: '[data-morph-id="title"], .vo-onb-title',
      "visual-card": ".vo-onb-visual-card",
      "visual-tag": ".vo-onb-visual-tag"
    };
    Object.keys(selectors).forEach(function (key) {
      var el = panel.querySelector(selectors[key]);
      if (el) {
        map[key] = el.getBoundingClientRect();
      }
    });
    return map;
  }

  function getVisualChildren(visualCard) {
    if (!visualCard || !visualCard.children) {
      return [];
    }
    var out = [];
    for (var i = 0; i < visualCard.children.length; i += 1) {
      var ch = visualCard.children[i];
      if (!ch.classList.contains("vo-onb-visual-tag")) {
        out.push(ch);
      }
    }
    return out;
  }

  function computeMorphVariation(fromStep, toStep, baseMode) {
    var mode = VALID_MODES[baseMode] ? baseMode : "morph";
    if (mode !== "morph") {
      return mode;
    }
    // Primary Morph-style presentation with subtle slide-appropriate depth accents
    if ((fromStep === 2 && toStep === 3) || (fromStep === 3 && toStep === 2)) {
      return "morph-zoom";
    }
    if (toStep === 5 || fromStep === 5) {
      return "morph-dissolve";
    }
    return "morph";
  }

  function runCanvaPresentationTransition(opts) {
    var outgoing = opts.outgoing;
    var incoming = opts.incoming;
    var viewport = opts.viewport;
    var dir = opts.direction;
    var preset = computeMorphVariation(opts.fromStep, opts.toStep, opts.mode);
    var anims = [];

    var startHeight = viewport.offsetHeight;
    viewport.style.height = startHeight + "px";

    // Measure FIRST shared rects while outgoing is visible
    var firstRects = measureSharedRects(outgoing);

    // Prepare overlapping layers: outgoing stays solid underneath while incoming morphs in cleanly above
    outgoing.classList.remove("is-current", "is-entering", "is-exiting");
    outgoing.classList.add("is-exiting");

    incoming.classList.remove("is-hidden", "is-exiting", "is-entering");
    incoming.classList.add("is-current", "is-entering");
    void incoming.offsetWidth;

    var targetHeight = incoming.scrollHeight || startHeight;
    viewport.style.height = Math.max(startHeight, targetHeight) + "px";

    // Measure LAST shared rects of incoming slide
    var lastRects = measureSharedRects(incoming);

    var outCopy = outgoing.querySelector(".vo-onb-copy-card");
    var inCopy = incoming.querySelector(".vo-onb-copy-card");
    var outVisual = outgoing.querySelector(".vo-onb-visual-card");
    var inVisual = incoming.querySelector(".vo-onb-visual-card");
    var outOrb = outgoing.querySelector(".vo-onb-icon-orb");
    var inOrb = incoming.querySelector(".vo-onb-icon-orb");
    var outTitle = outgoing.querySelector(".vo-onb-title");
    var inTitle = incoming.querySelector(".vo-onb-title");
    var outDesc = outgoing.querySelector(".vo-onb-desc");
    var inDesc = incoming.querySelector(".vo-onb-desc");
    var outDone = outgoing.querySelector(".vo-onb-done-banner");
    var inDone = incoming.querySelector(".vo-onb-done-banner");
    var outVisualTag = outgoing.querySelector(".vo-onb-visual-tag");
    var inVisualTag = incoming.querySelector(".vo-onb-visual-tag");
    var outChips = outgoing.querySelectorAll(".vo-onb-mod-chip");
    var inChips = incoming.querySelectorAll(".vo-onb-mod-chip");
    var outVisualBodies = getVisualChildren(outVisual);
    var inVisualBodies = getVisualChildren(inVisual);

    var isPureDissolve = preset === "dissolve";
    var isPureZoom = preset === "zoom";
    var isPureSlide = preset === "slide";
    var isMorphZoom = preset === "morph-zoom";
    var isMorphDissolve = preset === "morph-dissolve";

    var driftX = isPureDissolve ? 0 : isPureSlide ? 36 * dir : isPureZoom ? 8 * dir : 18 * dir;
    var exitScale = isPureZoom ? 0.96 : isMorphZoom ? 0.985 : 0.992;
    var enterScale = isPureZoom ? 1.035 : isMorphZoom ? 0.975 : 0.988;

    // ---------------------------------------------------------
    // LAYER 1 (0–650ms): Shared Container Morph & Smooth Blending
    // ---------------------------------------------------------
    safeAnimate(
      outgoing,
      [
        { opacity: 1, transform: "translate3d(0, 0, 0) scale(1)" },
        {
          opacity: 0,
          transform: "translate3d(" + -driftX * 0.65 + "px, 0, 0) scale(" + exitScale + ")"
        }
      ],
      { duration: 560, delay: 90, easing: EASING, fill: "both" },
      anims
    );

    if (outCopy) {
      safeAnimate(
        outCopy,
        [
          { opacity: 1, transform: "translate3d(0,0,0) scale(1)" },
          { opacity: 0.15, transform: "translate3d(" + -driftX * 0.5 + "px, 0, 0) scale(0.99)" }
        ],
        { duration: 480, delay: 40, easing: EASING, fill: "both" },
        anims
      );
    }

    if (inCopy) {
      var copyDx = 0;
      var copyDy = 0;
      if (firstRects["copy-card"] && lastRects["copy-card"] && !isPureDissolve) {
        copyDx = firstRects["copy-card"].left - lastRects["copy-card"].left + driftX * 0.55;
        copyDy = firstRects["copy-card"].top - lastRects["copy-card"].top;
      } else {
        copyDx = driftX * 0.65;
      }
      safeAnimate(
        inCopy,
        [
          {
            opacity: 0.18,
            transform:
              "translate3d(" + copyDx + "px, " + copyDy + "px, 0) scale(" + enterScale + ")"
          },
          { opacity: 1, transform: "translate3d(0, 0, 0) scale(1)" }
        ],
        { duration: 640, delay: 0, easing: EASING, fill: "both" },
        anims
      );
    }

    if (outVisual) {
      safeAnimate(
        outVisual,
        [
          { opacity: 1, transform: "translate3d(0,0,0) scale(1)" },
          {
            opacity: 0.2,
            transform:
              "translate3d(" + -driftX * 0.45 + "px, 0, 0) scale(" + exitScale + ")"
          }
        ],
        { duration: 520, delay: 60, easing: EASING, fill: "both" },
        anims
      );
    }

    if (inVisual) {
      var visDx = 0;
      var visDy = 0;
      if (firstRects["visual-card"] && lastRects["visual-card"] && !isPureDissolve) {
        visDx = firstRects["visual-card"].left - lastRects["visual-card"].left + driftX * 0.45;
        visDy = firstRects["visual-card"].top - lastRects["visual-card"].top;
      } else {
        visDx = driftX * 0.55;
      }
      safeAnimate(
        inVisual,
        [
          {
            opacity: isPureDissolve || isMorphDissolve ? 0.15 : 0.28,
            transform:
              "translate3d(" + visDx + "px, " + visDy + "px, 0) scale(" + enterScale + ")"
          },
          { opacity: 1, transform: "translate3d(0, 0, 0) scale(1)" }
        ],
        { duration: 650, delay: 0, easing: EASING, fill: "both" },
        anims
      );
    }

    // ---------------------------------------------------------
    // LAYER 2 (100–600ms): Main Illustration & Icon Orb Morph
    // ---------------------------------------------------------
    if (outOrb) {
      safeAnimate(
        outOrb,
        [
          { opacity: 1, transform: "scale(1) rotate(0deg)" },
          { opacity: 0, transform: "scale(0.84) rotate(" + -6 * dir + "deg)" }
        ],
        { duration: 280, delay: 0, easing: EASING, fill: "both" },
        anims
      );
    }
    if (inOrb) {
      var orbDx = 0;
      var orbDy = 0;
      if (firstRects["icon-orb"] && lastRects["icon-orb"]) {
        orbDx = firstRects["icon-orb"].left - lastRects["icon-orb"].left;
        orbDy = firstRects["icon-orb"].top - lastRects["icon-orb"].top;
      }
      safeAnimate(
        inOrb,
        [
          {
            opacity: 0,
            transform:
              "translate3d(" +
              (orbDx + driftX * 0.4) +
              "px, " +
              (orbDy + 4) +
              "px, 0) scale(0.82)"
          },
          { opacity: 1, transform: "translate3d(0, 0, 0) scale(1)" }
        ],
        { duration: 480, delay: 90, easing: EASING, fill: "both" },
        anims
      );
    }

    if (outVisualTag) {
      safeAnimate(
        outVisualTag,
        [
          { opacity: 1, transform: "translate3d(0,0,0)" },
          { opacity: 0, transform: "translate3d(" + -12 * dir + "px, -4px, 0)" }
        ],
        { duration: 280, delay: 0, easing: EASING, fill: "both" },
        anims
      );
    }
    if (inVisualTag) {
      var tagDx = 0;
      var tagDy = 0;
      if (firstRects["visual-tag"] && lastRects["visual-tag"]) {
        tagDx = firstRects["visual-tag"].left - lastRects["visual-tag"].left;
        tagDy = firstRects["visual-tag"].top - lastRects["visual-tag"].top;
      }
      safeAnimate(
        inVisualTag,
        [
          {
            opacity: 0,
            transform: "translate3d(" + (tagDx + 12 * dir) + "px, " + tagDy + "px, 0) scale(0.95)"
          },
          { opacity: 1, transform: "translate3d(0, 0, 0) scale(1)" }
        ],
        { duration: 460, delay: 100, easing: EASING, fill: "both" },
        anims
      );
    }

    outVisualBodies.forEach(function (el, idx) {
      safeAnimate(
        el,
        [
          { opacity: 1, transform: "translate3d(0,0,0) scale(1)" },
          { opacity: 0, transform: "translate3d(" + -14 * dir + "px, -4px, 0) scale(0.96)" }
        ],
        { duration: 300, delay: idx * 25, easing: EASING, fill: "both" },
        anims
      );
    });

    inVisualBodies.forEach(function (el, idx) {
      safeAnimate(
        el,
        [
          {
            opacity: 0,
            transform:
              "translate3d(" +
              (isPureDissolve ? 0 : 18 * dir) +
              "px, 8px, 0) scale(" +
              (isPureZoom ? 1.04 : 0.94) +
              ")"
          },
          { opacity: 1, transform: "translate3d(0, 0, 0) scale(1)" }
        ],
        { duration: 480, delay: Math.min(200, 100 + idx * 45), easing: EASING, fill: "both" },
        anims
      );
    });

    // ---------------------------------------------------------
    // LAYER 3 (120–550ms): Shared FLIP Heading Morph
    // ---------------------------------------------------------
    if (outTitle) {
      safeAnimate(
        outTitle,
        [
          { opacity: 1, transform: "translate3d(0,0,0)" },
          { opacity: 0, transform: "translate3d(" + -14 * dir + "px, -6px, 0) scale(0.98)" }
        ],
        { duration: 290, delay: 0, easing: EASING, fill: "both" },
        anims
      );
    }
    if (inTitle) {
      var titleDx = 0;
      var titleDy = 0;
      if (firstRects.title && lastRects.title && !isPureDissolve) {
        titleDx = firstRects.title.left - lastRects.title.left;
        titleDy = firstRects.title.top - lastRects.title.top;
      }
      safeAnimate(
        inTitle,
        [
          {
            opacity: 0,
            transform:
              "translate3d(" +
              (titleDx + (isPureDissolve ? 0 : 18 * dir)) +
              "px, " +
              (titleDy + 8) +
              "px, 0) scale(0.97)"
          },
          { opacity: 1, transform: "translate3d(0, 0, 0) scale(1)" }
        ],
        { duration: 430, delay: 120, easing: EASING, fill: "both" },
        anims
      );
    }

    // ---------------------------------------------------------
    // LAYER 4 (180–600ms): Description & Banner Reveal
    // ---------------------------------------------------------
    if (outDesc) {
      safeAnimate(
        outDesc,
        [
          { opacity: 1, transform: "translate3d(0,0,0)" },
          { opacity: 0, transform: "translate3d(" + -10 * dir + "px, 0, 0)" }
        ],
        { duration: 260, delay: 0, easing: EASING, fill: "both" },
        anims
      );
    }
    if (outDone) {
      safeAnimate(
        outDone,
        [
          { opacity: 1, transform: "scale(1)" },
          { opacity: 0, transform: "scale(0.96)" }
        ],
        { duration: 240, delay: 0, easing: EASING, fill: "both" },
        anims
      );
    }
    if (inDesc) {
      safeAnimate(
        inDesc,
        [
          { opacity: 0, transform: "translate3d(" + (isPureDissolve ? 0 : 14 * dir) + "px, 9px, 0)" },
          { opacity: 1, transform: "translate3d(0, 0, 0)" }
        ],
        { duration: 420, delay: 180, easing: EASING, fill: "both" },
        anims
      );
    }
    if (inDone) {
      safeAnimate(
        inDone,
        [
          { opacity: 0, transform: "translate3d(0, 10px, 0) scale(0.96)" },
          { opacity: 1, transform: "translate3d(0, 0, 0) scale(1)" }
        ],
        { duration: 410, delay: 220, easing: EASING, fill: "both" },
        anims
      );
    }

    // ---------------------------------------------------------
    // LAYER 5 (250–700ms): Staggered Module Chips Entrance
    // ---------------------------------------------------------
    for (var oc = 0; oc < outChips.length; oc += 1) {
      safeAnimate(
        outChips[oc],
        [
          { opacity: 1, transform: "scale(1)" },
          { opacity: 0, transform: "scale(0.9)" }
        ],
        { duration: 220, delay: 0, easing: EASING, fill: "both" },
        anims
      );
    }
    for (var ic = 0; ic < inChips.length; ic += 1) {
      var chipDelay = Math.min(430, 250 + ic * 55);
      var chipDur = Math.max(260, 700 - chipDelay);
      safeAnimate(
        inChips[ic],
        [
          {
            opacity: 0,
            transform: "translate3d(" + (isPureDissolve ? 0 : 10 * dir) + "px, 7px, 0) scale(0.92)"
          },
          { opacity: 1, transform: "translate3d(0, 0, 0) scale(1)" }
        ],
        { duration: chipDur, delay: chipDelay, easing: EASING, fill: "both" },
        anims
      );
    }

    return {
      preset: preset,
      targetHeight: targetHeight,
      animations: anims,
      cleanup: function () {
        anims.forEach(function (a) {
          try {
            a.cancel();
          } catch (_) {}
        });
        outgoing.classList.remove("is-exiting", "is-entering");
        outgoing.classList.add("is-hidden");
        incoming.classList.remove("is-entering", "is-exiting");
        incoming.classList.add("is-current");
        viewport.style.height = targetHeight + "px";
        var parentWin = viewport.ownerDocument.defaultView;
        if (parentWin && parentWin.requestAnimationFrame) {
          parentWin.requestAnimationFrame(function () {
            viewport.style.height = "";
          });
        } else {
          viewport.style.height = "";
        }
      }
    };
  }

  function initCarousel() {
    var win = window.parent || window;
    var doc = win.document;
    if (!doc) {
      return;
    }

    var root = doc.querySelector(".vo-onb-root");
    if (!root) {
      return;
    }
    var dialog = root.closest('[role="dialog"], [data-testid="stDialog"]');
    var viewport = root.querySelector(".vo-onb-viewport");
    if (!viewport) {
      return;
    }

    if (dialog && !dialog.dataset.voOnbOpened) {
      dialog.dataset.voOnbOpened = "1";
      dialog.classList.add("vo-onb-dialog-shell");
    }

    if (viewport.dataset.voOnbReady === "1") {
      return;
    }
    viewport.dataset.voOnbReady = "1";

    var total = parseInt(viewport.dataset.onbTotal || "5", 10) || 5;
    var initialStep = parseInt(viewport.dataset.onbInitial || "1", 10) || 1;
    var progressTpl = viewport.dataset.onbProgressTpl || "Step __CUR__ of 5";
    var nextLabel = viewport.dataset.onbNextLabel || "Next \u2192";
    var finishLabel = viewport.dataset.onbFinishLabel || "Finish Tour \u2713";
    var prevLabel = viewport.dataset.onbPrevLabel || "\u2190 Previous";

    var state = {
      currentStep: initialStep,
      previousStep: initialStep,
      direction: 1,
      mode: VALID_MODES[viewport.dataset.transition] ? viewport.dataset.transition : "morph",
      lastAppliedPreset: "morph",
      isTransitioning: false,
      cleanupTimer: null
    };

    // Reusable transition preset switcher API
    win.__voSetOnboardingTransition = function (mode) {
      if (VALID_MODES[mode]) {
        state.mode = mode;
        root.dataset.transition = mode;
        viewport.dataset.transition = mode;
        return mode;
      }
      return state.mode;
    };

    var panels = {};
    var panelEls = viewport.querySelectorAll(".vo-onb-panel[data-onb-step]");
    for (var i = 0; i < panelEls.length; i += 1) {
      var stepNum = parseInt(panelEls[i].getAttribute("data-onb-step"), 10);
      if (stepNum) {
        panels[stepNum] = panelEls[i];
      }
    }

    function getNavScope() {
      return dialog || root.parentElement || doc;
    }

    function getPrevButton() {
      var scope = getNavScope();
      return (
        scope.querySelector(".st-key-onb_btn_prev button") ||
        scope.querySelector("button.vo-onb-js-prev")
      );
    }

    function getNextOrFinishButton() {
      var scope = getNavScope();
      return (
        scope.querySelector(".st-key-onb_btn_next button") ||
        scope.querySelector(".st-key-onb_btn_finish button")
      );
    }

    function getSkipButton() {
      var scope = getNavScope();
      return scope.querySelector(".st-key-onb_btn_skip button");
    }

    function getCommitFinishButton() {
      var scope = getNavScope();
      return (
        scope.querySelector(".st-key-_onb_btn_commit_finish button") ||
        scope.querySelector(".st-key-onb_btn_finish button")
      );
    }

    function syncChrome(step) {
      var pill = root.querySelector(".vo-onb-step-pill");
      if (pill) {
        pill.textContent = formatProgress(progressTpl, step, total);
      }

      var scope = getNavScope();
      var footerCounter = scope.querySelector(".vo-onb-center-prog, .vo-onb-footer-counter");
      if (footerCounter) {
        footerCounter.textContent = formatProgress(progressTpl, step, total);
      }

      var track = root.querySelector('.vo-onb-prog-track[role="progressbar"]');
      if (track) {
        track.setAttribute("aria-valuenow", String(step));
      }

      var fill = root.querySelector(".vo-onb-prog-fill");
      if (fill) {
        var pct = Math.max(20, Math.min(100, Math.round((step / total) * 100)));
        fill.style.width = pct + "%";
      }

      var nodes = root.querySelectorAll(".vo-onb-step-node[data-step]");
      for (var n = 0; n < nodes.length; n += 1) {
        var node = nodes[n];
        var s = parseInt(node.getAttribute("data-step"), 10);
        var dot = node.querySelector(".vo-onb-step-badge, .vo-onb-step-dot");
        node.classList.remove("is-done", "is-active", "is-pending");
        if (s < step) {
          node.classList.add("is-done");
          if (dot) {
            dot.textContent = "\u2713";
          }
        } else if (s === step) {
          node.classList.add("is-active");
          if (dot) {
            dot.textContent = String(s);
          }
        } else {
          node.classList.add("is-pending");
          if (dot) {
            dot.textContent = String(s);
          }
        }
      }

      var prevBtn = getPrevButton();
      if (prevBtn) {
        setButtonLabel(prevBtn, prevLabel);
        var atStart = step <= 1;
        prevBtn.disabled = atStart || state.isTransitioning;
        prevBtn.setAttribute("aria-disabled", atStart ? "true" : "false");
        prevBtn.classList.toggle("is-disabled", atStart);
        prevBtn.classList.toggle("is-transition-locked", state.isTransitioning);
      }

      var nextBtn = getNextOrFinishButton();
      if (nextBtn) {
        var isLast = step >= total;
        setButtonLabel(nextBtn, isLast ? finishLabel : nextLabel);
        nextBtn.dataset.onbMode = isLast ? "finish" : "next";
        nextBtn.classList.toggle("is-transition-locked", state.isTransitioning);
      }
    }

    function goToStep(targetStep) {
      if (state.isTransitioning) {
        return;
      }
      if (targetStep < 1 || targetStep > total || targetStep === state.currentStep) {
        return;
      }

      var fromStep = state.currentStep;
      var outgoing = panels[fromStep];
      var incoming = panels[targetStep];
      if (!outgoing || !incoming) {
        return;
      }

      var dir = targetStep > fromStep ? 1 : -1;
      state.previousStep = fromStep;
      state.currentStep = targetStep;
      state.direction = dir;
      state.isTransitioning = true;

      root.dataset.onbStep = String(targetStep);
      root.dataset.onbDirection = String(dir);

      var reduced = prefersReducedMotion(win);
      syncChrome(targetStep);

      if (reduced || typeof incoming.animate !== "function") {
        outgoing.classList.remove("is-current", "is-exiting", "is-entering");
        outgoing.classList.add("is-hidden");
        incoming.classList.remove("is-hidden", "is-exiting", "is-entering");
        incoming.classList.add("is-current");
        state.isTransitioning = false;
        syncChrome(targetStep);
        return;
      }

      var runner = runCanvaPresentationTransition({
        outgoing: outgoing,
        incoming: incoming,
        viewport: viewport,
        direction: dir,
        fromStep: fromStep,
        toStep: targetStep,
        mode: state.mode
      });
      state.lastAppliedPreset = runner.preset;
      root.dataset.activePreset = runner.preset;

      var settled = false;
      function finishTransition() {
        if (settled) {
          return;
        }
        settled = true;
        if (state.cleanupTimer) {
          win.clearTimeout(state.cleanupTimer);
          state.cleanupTimer = null;
        }
        runner.cleanup();
        state.isTransitioning = false;
        syncChrome(state.currentStep);
      }

      if (runner.animations.length && typeof win.Promise === "function") {
        win.Promise.all(
          runner.animations.map(function (a) {
            return a.finished.catch(function () {
              return null;
            });
          })
        ).then(finishTransition);
      }
      state.cleanupTimer = win.setTimeout(finishTransition, TRANSITION_SAFETY_MS);
    }

    function fadeOutAndTrigger(buttonGetter, extraDelayMs) {
      if (state.isTransitioning) {
        return;
      }
      state.isTransitioning = true;
      syncChrome(state.currentStep);

      var reduced = prefersReducedMotion(win);
      var waitMs = reduced ? 20 : extraDelayMs || 0;

      win.setTimeout(function () {
        if (dialog && !reduced) {
          dialog.classList.add("vo-onb-closing");
          var modalWrap = dialog.closest('[data-testid="stDialog"], [data-baseweb="modal"]');
          if (modalWrap) {
            modalWrap.classList.add("vo-onb-backdrop-closing");
          }
        }
        win.setTimeout(function () {
          var targetBtn = buttonGetter();
          if (targetBtn) {
            root.__voAllowNativeClick = true;
            targetBtn.disabled = false;
            targetBtn.click();
          }
        }, reduced ? 10 : CLOSE_FADE_MS);
      }, waitMs);
    }

    function handleFinish() {
      var banner = panels[total]
        ? panels[total].querySelector(".vo-onb-done-banner")
        : root.querySelector(".vo-onb-done-banner");
      if (banner && !prefersReducedMotion(win)) {
        banner.classList.add("is-celebrating");
        spawnConfetti(banner);
      }
      fadeOutAndTrigger(getCommitFinishButton, FINISH_CELEBRATE_MS);
    }

    function handleSkip() {
      fadeOutAndTrigger(getSkipButton, 0);
    }

    var scope = getNavScope();
    if (scope && !scope.dataset.voOnbBound) {
      scope.dataset.voOnbBound = "1";
      scope.addEventListener(
        "click",
        function (ev) {
          if (root.__voAllowNativeClick) {
            return;
          }
          var target = ev.target;
          if (!target || !target.closest) {
            return;
          }

          var prevWrapBtn = target.closest(
            ".st-key-onb_btn_prev button, button.vo-onb-js-prev"
          );
          if (prevWrapBtn) {
            ev.preventDefault();
            ev.stopImmediatePropagation();
            if (!state.isTransitioning && state.currentStep > 1) {
              goToStep(state.currentStep - 1);
            }
            return;
          }

          var nextWrapBtn = target.closest(
            ".st-key-onb_btn_next button, .st-key-onb_btn_finish button"
          );
          if (nextWrapBtn) {
            ev.preventDefault();
            ev.stopImmediatePropagation();
            if (state.isTransitioning) {
              return;
            }
            if (
              nextWrapBtn.dataset.onbMode === "finish" ||
              state.currentStep >= total
            ) {
              handleFinish();
            } else {
              goToStep(state.currentStep + 1);
            }
            return;
          }

          var skipWrapBtn = target.closest(".st-key-onb_btn_skip button");
          if (skipWrapBtn) {
            ev.preventDefault();
            ev.stopImmediatePropagation();
            handleSkip();
            return;
          }

          var nodeBtn = target.closest(".vo-onb-step-node[data-step]");
          if (nodeBtn) {
            var desired = parseInt(nodeBtn.getAttribute("data-step"), 10);
            if (desired && desired !== state.currentStep) {
              ev.preventDefault();
              goToStep(desired);
            }
          }
        },
        true
      );

      scope.addEventListener("keydown", function (ev) {
        if (state.isTransitioning) {
          return;
        }
        if (ev.key === "ArrowRight" && state.currentStep < total) {
          ev.preventDefault();
          goToStep(state.currentStep + 1);
        } else if (ev.key === "ArrowLeft" && state.currentStep > 1) {
          ev.preventDefault();
          goToStep(state.currentStep - 1);
        }
      });
    }

    root.dataset.onbStep = String(state.currentStep);
    root.dataset.transition = state.mode;
    syncChrome(state.currentStep);
  }

  initCarousel();
  var parentWin = window.parent || window;
  if (parentWin && parentWin.requestAnimationFrame) {
    parentWin.requestAnimationFrame(initCarousel);
  }
  parentWin.setTimeout(initCarousel, 60);
})();
