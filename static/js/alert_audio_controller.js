/**
 * VitalOptima Browser Audio & Multilingual Speech Controller (R5.2 Stage 2)
 * Uses Web Audio API (no external audio assets) + SpeechSynthesis API.
 * Supports browser execution (window.VitalOptimaAudio) and Node.js unit testing.
 */
(function (root, factory) {
    if (typeof module === "object" && module.exports) {
        module.exports = factory();
    } else {
        root.VitalOptimaAudio = factory();
    }
})(typeof window !== "undefined" ? window : globalThis, function () {
    "use strict";

    var LEDGER_KEY = "vo_delivered_alert_ids";
    var MAX_LEDGER = 200;
    var MAX_QUEUE = 15;
    var MAX_RETRIES = 2;
    var PRIORITY_RANK = { EMERGENCY: 0, CRITICAL: 1, WARNING: 2, INFO: 3, SUCCESS: 4 };

    function isHighPrioritySeverity(sev) {
        var s = String(sev || "").toUpperCase();
        return s === "CRITICAL" || s === "EMERGENCY";
    }

    function createController(deps) {
        deps = deps || {};
        var win = deps.window || (typeof window !== "undefined" ? window : {});
        var storage = deps.localStorage || (win && win.localStorage ? win.localStorage : null);
        var speech = deps.speechSynthesis !== undefined ? deps.speechSynthesis : (win && win.speechSynthesis ? win.speechSynthesis : null);
        var UtteranceCtor = deps.SpeechSynthesisUtterance || (win && win.SpeechSynthesisUtterance ? win.SpeechSynthesisUtterance : null);
        var AudioCtxCtor = deps.AudioContext || (win && (win.AudioContext || win.webkitAudioContext) ? (win.AudioContext || win.webkitAudioContext) : null);
        var AudioCtor = deps.Audio || (win && win.Audio ? win.Audio : null);

        var state = {
            audioCtx: null,
            audioStatus: "waiting_permission", // waiting_permission | enabled | blocked | unavailable
            lastError: "",
            lastSpeechError: "",
            lastPlaybackStatus: "idle",
            activeUtterance: null,
            activeHtmlAudio: null,
            missingVoiceForLocale: null,
            pendingRetrySpeech: null,
            retryItems: [],
            speakTimer: null,
            watchdogTimer: null,
            voiceListenerAttached: false,
            onStatusChange: null,
            localProviderInfo: { available: false, provider: "piper_local", model_name: "te_IN-padmavathi-medium", last_status: "idle", last_error: "" },
            queue: [],
            isProcessing: false,
            currentVoiceSeverity: null,
            soundBusyUntil: 0,
            lastSoundMode: null,
            activeOscillators: [],
            config: {
                soundEnabled: true,
                voiceEnabled: true,
                muted: false,
                volume: 0.45,
                locale: "en-IN",
            },
            voices: [],
        };

        function loadLedger() {
            if (!storage) return [];
            try {
                var raw = storage.getItem(LEDGER_KEY);
                var parsed = raw ? JSON.parse(raw) : [];
                return Array.isArray(parsed) ? parsed : [];
            } catch (_e) {
                return [];
            }
        }

        function saveLedger(ids) {
            if (!storage) return;
            try {
                var trimmed = ids.slice(-MAX_LEDGER);
                storage.setItem(LEDGER_KEY, JSON.stringify(trimmed));
            } catch (_e) {}
        }

        function isDelivered(alertId) {
            return loadLedger().indexOf(String(alertId)) !== -1;
        }

        function markDelivered(alertId) {
            var ids = loadLedger();
            var idStr = String(alertId);
            if (ids.indexOf(idStr) === -1) {
                ids.push(idStr);
                saveLedger(ids);
            }
        }

        function clearLedger() {
            if (!storage) return;
            try {
                storage.removeItem(LEDGER_KEY);
            } catch (_e) {}
        }

        function normalizeLocale(loc) {
            return String(loc || "").trim().replace(/_/g, "-").toLowerCase();
        }

        function refreshVoices() {
            if (!speech || typeof speech.getVoices !== "function") {
                state.voices = [];
                return state.voices;
            }
            try {
                state.voices = speech.getVoices() || [];
            } catch (_e) {
                state.voices = [];
            }
            return state.voices;
        }

        function clearTimers() {
            if (state.speakTimer && win && typeof win.clearTimeout === "function") {
                try { win.clearTimeout(state.speakTimer); } catch (_e) {}
            }
            state.speakTimer = null;
            if (state.watchdogTimer && win && typeof win.clearTimeout === "function") {
                try { win.clearTimeout(state.watchdogTimer); } catch (_e) {}
            }
            state.watchdogTimer = null;
        }

        function cancelActiveSpeech(forceCancel) {
            clearTimers();
            if (state.activeUtterance) {
                state.activeUtterance._voCancelled = true;
                state.activeUtterance = null;
            }
            var didCancel = false;
            if (speech && typeof speech.cancel === "function" && (forceCancel || speech.speaking || speech.pending)) {
                try {
                    speech.cancel();
                    didCancel = true;
                } catch (_e) {}
            }
            return didCancel;
        }

        function notifyStatus(locale) {
            if (typeof state.onStatusChange === "function") {
                try { state.onStatusChange(getVoiceDiagnostics(locale || state.config.locale)); } catch (_e) {}
            }
        }

        function handleVoicesChanged() {
            var updated = refreshVoices();
            var activeLoc = state.config.locale || "en-IN";
            var matched = selectVoiceForLocale(updated, activeLoc);
            if (matched && state.missingVoiceForLocale && normalizeLocale(state.missingVoiceForLocale) === normalizeLocale(activeLoc)) {
                state.missingVoiceForLocale = null;
            }
            if (state.pendingRetrySpeech && !state.config.muted) {
                var retry = state.pendingRetrySpeech;
                var retryVoice = selectVoiceForLocale(updated, retry.locale);
                if (retryVoice) {
                    state.pendingRetrySpeech = null;
                    speakText(retry.text, retry.locale, retry.volume, retry.onDone, retry.opts);
                }
            }
            if (state.retryItems.length > 0 && !state.config.muted && state.config.voiceEnabled) {
                retryPendingAlerts();
            }
            notifyStatus(activeLoc);
        }

        if (speech && typeof speech === "object" && !state.voiceListenerAttached) {
            state.voiceListenerAttached = true;
            refreshVoices();
            try {
                if (typeof speech.addEventListener === "function") {
                    speech.addEventListener("voiceschanged", handleVoicesChanged);
                } else {
                    speech.onvoiceschanged = handleVoicesChanged;
                }
            } catch (_e) {
                try { speech.onvoiceschanged = handleVoicesChanged; } catch (_e2) {}
            }
        }

        function selectVoiceForLocale(voices, locale) {
            var list = Array.isArray(voices) ? voices : refreshVoices();
            if (!list || list.length === 0) return null;
            var target = normalizeLocale(locale || "en-IN");
            var base = target.split("-")[0];

            // 1. Exact normalized locale match (e.g. te-in, hi-in, en-in, te_IN)
            for (var i = 0; i < list.length; i++) {
                if (normalizeLocale(list[i].lang) === target) {
                    return list[i];
                }
            }
            // 2. Base language fallback (e.g. te, te-in-x-default, hi, en-us)
            for (var j = 0; j < list.length; j++) {
                var vLang = normalizeLocale(list[j].lang);
                if (vLang === base || vLang.indexOf(base + "-") === 0) {
                    return list[j];
                }
            }
            // 3. Telugu-specific ISO-639-2 ('tel') or explicit Telugu name match when lang is empty/undetermined
            if (base === "te") {
                for (var k = 0; k < list.length; k++) {
                    var kLang = normalizeLocale(list[k].lang);
                    var kName = String(list[k].name || "").toLowerCase();
                    if (kLang === "tel" || kLang.indexOf("tel-") === 0) {
                        return list[k];
                    }
                    if ((!kLang || kLang === "und") && (kName.indexOf("telugu") !== -1 || kName.indexOf("తెలుగు") !== -1)) {
                        return list[k];
                    }
                }
            }
            return null;
        }

        function detectBrowser() {
            try {
                var ua = (win && win.navigator && win.navigator.userAgent) ? String(win.navigator.userAgent) : "";
                if (!ua) return { name: "Unknown", isChrome: false, isEdge: false };
                var edg = ua.match(/Edg\/(\d+)/);
                if (edg) return { name: "Microsoft Edge " + edg[1], isChrome: false, isEdge: true };
                var chr = ua.match(/Chrome\/(\d+)/);
                if (chr) return { name: "Google Chrome " + chr[1], isChrome: true, isEdge: false };
                var ff = ua.match(/Firefox\/(\d+)/);
                if (ff) return { name: "Mozilla Firefox " + ff[1], isChrome: false, isEdge: false };
                if (ua.indexOf("Safari") !== -1) return { name: "Safari", isChrome: false, isEdge: false };
                return { name: "Browser", isChrome: false, isEdge: false };
            } catch (_e) {
                return { name: "Unknown", isChrome: false, isEdge: false };
            }
        }

        function countVoicesForLocale(voices, locale) {
            var list = Array.isArray(voices) ? voices : [];
            var base = normalizeLocale(locale || "en-IN").split("-")[0];
            var count = 0;
            for (var i = 0; i < list.length; i++) {
                var vLang = normalizeLocale(list[i].lang);
                var vName = String(list[i].name || "").toLowerCase();
                if (vLang === base || vLang.indexOf(base + "-") === 0) {
                    count++;
                } else if (base === "te" && (vLang === "tel" || vLang.indexOf("tel-") === 0 || ((!vLang || vLang === "und") && (vName.indexOf("telugu") !== -1 || vName.indexOf("తెలుగు") !== -1)))) {
                    count++;
                }
            }
            return count;
        }

        function getVoiceDiagnostics(locale) {
            var loc = locale || state.config.locale || "en-IN";
            var voices = refreshVoices();
            var matched = selectVoiceForLocale(voices, loc);
            var browser = detectBrowser();
            var speechAvailable = Boolean(speech && UtteranceCtor && typeof speech.speak === "function");
            var localeVoiceCount = countVoicesForLocale(voices, loc);
            var base = normalizeLocale(loc).split("-")[0];
            var localReady = Boolean(base === "te" && state.localProviderInfo && state.localProviderInfo.available);
            var activeProvider = matched ? "browser_native" : (localReady ? "local_piper_tts" : "unavailable");
            var isMissing = activeProvider === "unavailable";
            var playbackStatus = state.lastPlaybackStatus;
            if (!speechAvailable && !localReady) {
                playbackStatus = "unavailable";
            } else if (state.lastSpeechError) {
                playbackStatus = "error";
            } else if (isMissing) {
                playbackStatus = voices.length === 0 ? "loading_voices" : "missing_voice";
            }
            return {
                browser: browser.name,
                isChrome: browser.isChrome,
                isEdge: browser.isEdge,
                speechAvailable: speechAvailable,
                locale: loc,
                normalizedLocale: normalizeLocale(loc),
                totalVoices: voices.length,
                localeVoiceCount: localeVoiceCount,
                nativeVoiceAvailable: Boolean(matched),
                localProviderReady: localReady,
                localModelName: state.localProviderInfo ? state.localProviderInfo.model_name : "",
                activeProvider: activeProvider,
                matchedVoice: matched ? { name: String(matched.name || ""), lang: String(matched.lang || "") } : null,
                missingVoice: isMissing,
                lastSpeechError: state.lastSpeechError || "",
                playbackStatus: playbackStatus,
                audioStatus: state.audioStatus,
                retryPendingCount: state.retryItems.length,
            };
        }

        function primeSpeech() {
            if (!speech) return false;
            try {
                if (speech.paused && typeof speech.resume === "function") {
                    speech.resume();
                }
                refreshVoices();
                return true;
            } catch (_e) {
                return false;
            }
        }

        function unlockAudio() {
            if (!AudioCtxCtor) {
                state.audioStatus = "unavailable";
                return { ok: false, status: state.audioStatus, error: "Web Audio API unavailable" };
            }
            try {
                if (!state.audioCtx) {
                    state.audioCtx = new AudioCtxCtor();
                }
                if (state.audioCtx && state.audioCtx.state === "suspended" && typeof state.audioCtx.resume === "function") {
                    state.audioCtx.resume();
                }
                state.audioStatus = "enabled";
                state.lastError = "";
                if (state.retryItems.length > 0 && !state.config.muted && state.config.voiceEnabled) {
                    retryPendingAlerts();
                }
                notifyStatus(state.config.locale);
                return { ok: true, status: state.audioStatus, error: "" };
            } catch (err) {
                state.audioStatus = "blocked";
                state.lastError = String(err && err.message ? err.message : err);
                notifyStatus(state.config.locale);
                return { ok: false, status: state.audioStatus, error: state.lastError };
            }
        }

        function stopActiveSounds() {
            for (var i = 0; i < state.activeOscillators.length; i++) {
                try {
                    state.activeOscillators[i].stop();
                } catch (_e) {}
            }
            state.activeOscillators = [];
            state.soundBusyUntil = 0;
        }

        function playTone(freq, startOffset, duration, type, volume, opts) {
            opts = opts || {};
            if (!state.audioCtx) return;
            if (!opts.force && (state.config.muted || !state.config.soundEnabled)) return;
            try {
                var ctx = state.audioCtx;
                var osc = ctx.createOscillator();
                var gain = ctx.createGain();
                var baseNow = Number(ctx.currentTime || 0);
                var now = baseNow + startOffset;
                var attack = Math.min(Number(opts.attack || 0.005), duration * 0.25);
                var releaseStart = Math.max(now + attack, now + duration - Number(opts.release || 0.015));
                var scale = Number(opts.gainScale || 0.42);
                var safeVol = Math.max(0.01, Math.min(0.85, Number(volume || 0.45) * scale));

                osc.type = type || "sine";
                osc.frequency.setValueAtTime(freq, now);
                gain.gain.setValueAtTime(0.001, now);
                gain.gain.exponentialRampToValueAtTime(safeVol, now + attack);
                gain.gain.setValueAtTime(safeVol, releaseStart);
                gain.gain.exponentialRampToValueAtTime(0.001, now + duration);

                osc.connect(gain);
                gain.connect(ctx.destination);
                osc.start(now);
                osc.stop(now + duration + 0.01);
                state.activeOscillators.push(osc);
            } catch (err) {
                state.lastError = String(err && err.message ? err.message : err);
            }
        }

        function playBuzzer(soundMode, volume, opts) {
            opts = opts || {};
            if (!opts.force && (state.config.muted || !state.config.soundEnabled)) return false;
            if (!state.audioCtx) {
                var res = unlockAudio();
                if (!res.ok) return false;
            } else if (state.audioCtx.state === "suspended" && typeof state.audioCtx.resume === "function") {
                try { state.audioCtx.resume(); } catch (_e) {}
            }

            var nowMs = Date.now();
            if (!opts.force && nowMs < state.soundBusyUntil) {
                // Allow a critical buzzer to preempt a lower-priority warning tone cleanly
                if (soundMode === "critical_buzzer" && state.lastSoundMode !== "critical_buzzer") {
                    stopActiveSounds();
                } else {
                    return false;
                }
            } else if (opts.force) {
                stopActiveSounds();
            }

            if (soundMode === "critical_buzzer") {
                // Crisp 3-pulse urgent hospital buzzer: 150ms + 70ms + 150ms + 70ms + 150ms = 590ms
                playTone(1046.5, 0.00, 0.15, "sawtooth", volume, { force: opts.force, attack: 0.005, release: 0.015, gainScale: 0.44 });
                playTone(1046.5, 0.22, 0.15, "sawtooth", volume, { force: opts.force, attack: 0.005, release: 0.015, gainScale: 0.44 });
                playTone(1318.5, 0.44, 0.15, "sawtooth", volume, { force: opts.force, attack: 0.005, release: 0.015, gainScale: 0.46 });
                state.lastSoundMode = "critical_buzzer";
                state.soundBusyUntil = nowMs + 590;
                return true;
            }
            if (soundMode === "warning_tone") {
                // Short, soft 2-tone chime: 120ms + 40ms + 180ms = 340ms
                playTone(587.33, 0.00, 0.12, "sine", volume, { force: opts.force, attack: 0.008, release: 0.02, gainScale: 0.32 });
                playTone(783.99, 0.16, 0.18, "sine", volume, { force: opts.force, attack: 0.008, release: 0.025, gainScale: 0.32 });
                state.lastSoundMode = "warning_tone";
                state.soundBusyUntil = nowMs + 340;
                return true;
            }
            return false;
        }

        function stopActiveHtmlAudio() {
            if (state.activeHtmlAudio) {
                try {
                    state.activeHtmlAudio.onended = null;
                    state.activeHtmlAudio.onerror = null;
                    if (typeof state.activeHtmlAudio.pause === "function") {
                        state.activeHtmlAudio.pause();
                    }
                    state.activeHtmlAudio.currentTime = 0;
                    state.activeHtmlAudio.src = "";
                } catch (_e) {}
                state.activeHtmlAudio = null;
            }
        }

        function playLocalAudioUri(audioDataUri, locale, volume, onDone) {
            if (!audioDataUri || !AudioCtor) {
                state.lastSpeechError = !AudioCtor ? "HTMLAudioElement unavailable" : "No local audio data";
                state.lastPlaybackStatus = "error";
                notifyStatus(locale);
                if (onDone) onDone(false, state.lastSpeechError);
                return false;
            }
            stopActiveHtmlAudio();
            clearTimers();
            state.missingVoiceForLocale = null;
            state.lastSpeechError = "";
            try {
                var audio = new AudioCtor(String(audioDataUri));
                audio.volume = Math.max(0.0, Math.min(1.0, Number(volume || 0.45)));
                state.activeHtmlAudio = audio;
                state.lastPlaybackStatus = "starting";
                var finished = false;
                function finishAudio(ok, reason) {
                    if (finished) return;
                    finished = true;
                    clearTimers();
                    stopActiveHtmlAudio();
                    if (ok) {
                        state.lastPlaybackStatus = "completed";
                    } else {
                        state.lastSpeechError = reason || "Local Telugu audio playback failed";
                        state.lastPlaybackStatus = (reason === "not-allowed" || String(reason || "").toLowerCase().indexOf("notallowed") !== -1) ? "blocked" : "error";
                    }
                    notifyStatus(locale);
                    if (onDone) onDone(ok, reason || "");
                }
                audio.onplay = function () {
                    if (!finished) {
                        state.lastPlaybackStatus = "playing";
                        notifyStatus(locale);
                    }
                };
                audio.onended = function () { finishAudio(true, ""); };
                audio.onerror = function () { finishAudio(false, "Local Telugu audio playback failed"); };
                if (win && typeof win.setTimeout === "function") {
                    state.watchdogTimer = win.setTimeout(function () {
                        finishAudio(false, "audio_timeout");
                    }, 25000);
                }
                notifyStatus(locale);
                var playRes = typeof audio.play === "function" ? audio.play() : null;
                if (playRes && typeof playRes.then === "function") {
                    playRes.then(function () {
                        if (!finished) {
                            state.lastPlaybackStatus = "playing";
                            notifyStatus(locale);
                        }
                    }, function (err) {
                        var msg = String(err && err.message ? err.message : "Audio playback blocked");
                        var isBlocked = (err && err.name === "NotAllowedError") || msg.toLowerCase().indexOf("notallowed") !== -1 || msg.toLowerCase().indexOf("gesture") !== -1;
                        finishAudio(false, isBlocked ? "not-allowed" : msg);
                    });
                } else {
                    state.lastPlaybackStatus = "playing";
                    notifyStatus(locale);
                }
                return true;
            } catch (err) {
                clearTimers();
                stopActiveHtmlAudio();
                state.lastSpeechError = String(err && err.message ? err.message : err);
                state.lastPlaybackStatus = "error";
                notifyStatus(locale);
                if (onDone) onDone(false, state.lastSpeechError);
                return false;
            }
        }

        function speakText(text, locale, volume, onDone, opts) {
            opts = opts || {};
            if (!text || (!opts.force && (state.config.muted || !state.config.voiceEnabled))) {
                if (onDone) onDone(false, "disabled");
                return false;
            }
            var voices = refreshVoices();
            var chosenVoice = (speech && UtteranceCtor && typeof speech.speak === "function")
                ? selectVoiceForLocale(voices, locale)
                : null;

            // If native browser voice is unavailable (e.g. Chrome for te-IN), use local Telugu audio URI if provided
            if (!chosenVoice && opts.audioDataUri) {
                if (opts.cancelExisting) {
                    stopActiveHtmlAudio();
                    cancelActiveSpeech();
                }
                return playLocalAudioUri(opts.audioDataUri, locale, volume, onDone);
            }

            if (!speech || !UtteranceCtor || typeof speech.speak !== "function") {
                state.missingVoiceForLocale = locale;
                state.lastSpeechError = "SpeechSynthesis API unavailable";
                state.lastPlaybackStatus = "unavailable";
                notifyStatus(locale);
                if (onDone) onDone(false, "unavailable");
                return false;
            }
            if (!chosenVoice) {
                // Never speak untranslated or wrong-language voice (e.g. never speak Telugu with English/Hindi voice)
                state.missingVoiceForLocale = locale;
                if (voices.length === 0) {
                    state.pendingRetrySpeech = { text: text, locale: locale, volume: volume, onDone: onDone, opts: opts };
                    state.lastPlaybackStatus = "loading_voices";
                    notifyStatus(locale);
                    if (onDone) onDone(false, "loading_voices");
                } else {
                    state.pendingRetrySpeech = null;
                    state.lastPlaybackStatus = "missing_voice";
                    if (typeof console !== "undefined" && console.warn) {
                        console.warn("[VitalOptimaAudio] No browser voice available for locale:", locale, "Available voices:", voices.length);
                    }
                    notifyStatus(locale);
                    if (onDone) onDone(false, "missing_voice");
                }
                return false;
            }
            state.missingVoiceForLocale = null;
            state.pendingRetrySpeech = null;
            state.lastSpeechError = "";
            try {
                var didCancel = false;
                if (opts.cancelExisting) {
                    stopActiveHtmlAudio();
                    didCancel = cancelActiveSpeech(true);
                    state.isProcessing = false;
                    state.currentVoiceSeverity = null;
                }
                if (speech.paused && typeof speech.resume === "function") {
                    try { speech.resume(); } catch (_e) {}
                }
                var utt = new UtteranceCtor(String(text));
                utt._voCancelled = false;
                utt.lang = chosenVoice.lang || locale;
                utt.voice = chosenVoice;
                utt.volume = Math.max(0.0, Math.min(1.0, Number(volume || 0.45)));
                utt.rate = 1.05;
                utt.pitch = 1.0;
                // Keep strong reference so Chrome GC does not drop utterance callbacks
                state.activeUtterance = utt;
                state.lastPlaybackStatus = "starting";
                var settled = false;
                function finishSpeech(ok, reason) {
                    if (settled || utt._voCancelled) return;
                    settled = true;
                    clearTimers();
                    if (state.activeUtterance === utt) {
                        state.activeUtterance = null;
                    }
                    if (ok) {
                        state.lastPlaybackStatus = "completed";
                    } else {
                        var errStr = String(reason || "speech_playback_error");
                        state.lastSpeechError = errStr;
                        state.lastPlaybackStatus = (errStr === "not-allowed") ? "blocked" : "error";
                    }
                    notifyStatus(locale);
                    if (onDone) onDone(ok, reason || "");
                }
                utt.onstart = function () {
                    if (utt._voCancelled || settled) return;
                    state.lastPlaybackStatus = "playing";
                    notifyStatus(locale);
                };
                utt.onend = function () { finishSpeech(true, ""); };
                utt.onerror = function (ev) {
                    finishSpeech(false, (ev && ev.error) ? ev.error : "speech_playback_error");
                };
                function issueSpeak() {
                    if (utt._voCancelled || settled) return;
                    if (win && typeof win.setTimeout === "function") {
                        state.watchdogTimer = win.setTimeout(function () {
                            finishSpeech(false, "speech_timeout");
                        }, 25000);
                    }
                    speech.speak(utt);
                    notifyStatus(locale);
                }
                issueSpeak();
                return true;
            } catch (err) {
                clearTimers();
                state.activeUtterance = null;
                state.lastSpeechError = String(err && err.message ? err.message : err);
                state.lastPlaybackStatus = "error";
                notifyStatus(locale);
                if (onDone) onDone(false, state.lastSpeechError);
                return false;
            }
        }

        function setConfig(cfg) {
            cfg = cfg || {};
            var prevLocale = state.config.locale;
            state.config.soundEnabled = cfg.soundEnabled !== undefined ? Boolean(cfg.soundEnabled) : state.config.soundEnabled;
            state.config.voiceEnabled = cfg.voiceEnabled !== undefined ? Boolean(cfg.voiceEnabled) : state.config.voiceEnabled;
            state.config.muted = cfg.muted !== undefined ? Boolean(cfg.muted) : state.config.muted;
            if (cfg.volume !== undefined) state.config.volume = Number(cfg.volume);
            if (cfg.locale) state.config.locale = String(cfg.locale);
            if (cfg.localProvider && typeof cfg.localProvider === "object") {
                state.localProviderInfo = cfg.localProvider;
            }

            if (state.config.muted || (!state.config.soundEnabled && !state.config.voiceEnabled)) {
                state.queue = [];
                state.retryItems = [];
                state.isProcessing = false;
                state.currentVoiceSeverity = null;
                stopActiveSounds();
                stopActiveHtmlAudio();
                cancelActiveSpeech(true);
            } else if (prevLocale !== state.config.locale) {
                state.currentVoiceSeverity = null;
                stopActiveHtmlAudio();
                cancelActiveSpeech(true);
            }
        }

        function sortVoiceQueue() {
            state.queue.sort(function (x, y) {
                var kx = String(x.severity || "INFO").toUpperCase();
                var ky = String(y.severity || "INFO").toUpperCase();
                var rx = Object.prototype.hasOwnProperty.call(PRIORITY_RANK, kx) ? PRIORITY_RANK[kx] : 9;
                var ry = Object.prototype.hasOwnProperty.call(PRIORITY_RANK, ky) ? PRIORITY_RANK[ky] : 9;
                return rx - ry;
            });
            if (state.queue.length > MAX_QUEUE) {
                state.queue = state.queue.slice(0, MAX_QUEUE);
            }
        }

        function queueForRetry(item, reason) {
            var retryable = (reason === "not-allowed" || reason === "loading_voices" || reason === "audio-busy" || reason === "speech_timeout" || reason === "audio_timeout");
            var retries = Number(item._retryCount || 0);
            if (!retryable || retries >= MAX_RETRIES) {
                markDelivered(item.alert_id);
                return;
            }
            item._retryCount = retries + 1;
            var exists = state.retryItems.some(function (r) { return String(r.alert_id) === String(item.alert_id); });
            if (!exists && state.retryItems.length < MAX_QUEUE) {
                state.retryItems.push(item);
            }
        }

        function retryPendingAlerts() {
            if (!state.retryItems.length || state.config.muted || !state.config.voiceEnabled) return 0;
            var moved = 0;
            while (state.retryItems.length > 0) {
                var it = state.retryItems.shift();
                if (!it || !it.alert_id || isDelivered(it.alert_id)) continue;
                var inQ = state.queue.some(function (q) { return String(q.alert_id) === String(it.alert_id); });
                if (!inQ) {
                    state.queue.push(it);
                    moved++;
                }
            }
            if (moved > 0) {
                sortVoiceQueue();
                processNextVoice();
            }
            return moved;
        }

        function processNextVoice() {
            if (state.isProcessing || state.queue.length === 0) return;
            if (state.config.muted || !state.config.voiceEnabled) {
                state.queue = [];
                state.currentVoiceSeverity = null;
                return;
            }
            state.isProcessing = true;
            var item = state.queue.shift();
            state.currentVoiceSeverity = String(item.severity || "INFO").toUpperCase();

            if (item.spoken_text) {
                var spoke = speakText(item.spoken_text, item.locale || state.config.locale, state.config.volume, function (ok, reason) {
                    if (ok) {
                        markDelivered(item.alert_id);
                    } else {
                        queueForRetry(item, reason);
                    }
                    state.isProcessing = false;
                    state.currentVoiceSeverity = null;
                    processNextVoice();
                }, { audioDataUri: item.audio_data_uri || null });
                if (!spoke) {
                    state.isProcessing = false;
                    state.currentVoiceSeverity = null;
                    processNextVoice();
                }
            } else {
                markDelivered(item.alert_id);
                state.isProcessing = false;
                state.currentVoiceSeverity = null;
                processNextVoice();
            }
        }

        function enqueueAlerts(alerts, cfg) {
            if (cfg) setConfig(cfg);
            if (!Array.isArray(alerts) || alerts.length === 0) return 0;
            if (state.config.muted || (!state.config.soundEnabled && !state.config.voiceEnabled)) {
                // Do not accumulate backlog while muted/disabled
                return 0;
            }

            var added = 0;
            var newlyAdded = [];
            for (var i = 0; i < alerts.length; i++) {
                var a = alerts[i];
                if (!a || !a.alert_id) continue;
                var aid = String(a.alert_id);
                if (isDelivered(aid)) continue;
                var inQueue = state.queue.some(function (q) { return String(q.alert_id) === aid; });
                if (inQueue) continue;

                // Remove from retryItems if re-enqueued explicitly
                state.retryItems = state.retryItems.filter(function (r) { return String(r.alert_id) !== aid; });
                newlyAdded.push(a);
                if (state.config.voiceEnabled && a.spoken_text) {
                    state.queue.push(a);
                } else {
                    markDelivered(aid);
                }
                added++;
            }

            if (newlyAdded.length === 0) return 0;

            // 1. Immediate sound channel (never waits for voice queue)
            if (state.config.soundEnabled) {
                var hasCriticalSound = newlyAdded.some(function (x) { return x.sound_mode === "critical_buzzer"; });
                var hasWarningSound = newlyAdded.some(function (x) { return x.sound_mode === "warning_tone"; });
                if (hasCriticalSound) {
                    playBuzzer("critical_buzzer", state.config.volume);
                } else if (hasWarningSound) {
                    playBuzzer("warning_tone", state.config.volume);
                }
            }

            // 2. Priority voice queue: EMERGENCY (0) > CRITICAL (1) > WARNING (2) > INFO (3) > SUCCESS (4)
            if (state.config.voiceEnabled && state.queue.length > 0) {
                sortVoiceQueue();

                // Preempt lower-priority speech if an EMERGENCY or CRITICAL alert arrived
                var hasHighVoice = newlyAdded.some(function (x) {
                    return isHighPrioritySeverity(x.severity) && x.spoken_text;
                });
                if (hasHighVoice && state.isProcessing && !isHighPrioritySeverity(state.currentVoiceSeverity)) {
                    stopActiveHtmlAudio();
                    cancelActiveSpeech(true);
                    state.isProcessing = false;
                    state.currentVoiceSeverity = null;
                }

                processNextVoice();
            }
            return added;
        }

        function stopAllAudio() {
            state.queue = [];
            state.retryItems = [];
            state.isProcessing = false;
            state.currentVoiceSeverity = null;
            state.pendingRetrySpeech = null;
            stopActiveSounds();
            stopActiveHtmlAudio();
            cancelActiveSpeech(true);
            state.lastPlaybackStatus = "stopped";
            notifyStatus(state.config.locale);
        }

        return {
            getState: function () { return state; },
            setConfig: setConfig,
            unlockAudio: unlockAudio,
            primeSpeech: primeSpeech,
            refreshVoices: refreshVoices,
            selectVoiceForLocale: selectVoiceForLocale,
            getVoiceDiagnostics: getVoiceDiagnostics,
            setStatusListener: function (fn) { state.onStatusChange = typeof fn === "function" ? fn : null; },
            playBuzzer: playBuzzer,
            speakText: speakText,
            enqueueAlerts: enqueueAlerts,
            retryPendingAlerts: retryPendingAlerts,
            stopAllAudio: stopAllAudio,
            clearLedger: clearLedger,
            isDelivered: isDelivered,
            loadLedger: loadLedger,
        };
    }

    return {
        createController: createController,
        LEDGER_KEY: LEDGER_KEY,
        MAX_LEDGER: MAX_LEDGER,
        MAX_QUEUE: MAX_QUEUE,
    };
});
