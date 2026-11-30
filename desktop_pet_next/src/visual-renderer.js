import { createPortraitIdleAnimation } from './portrait-idle-animation.js';
import { createPortraitTransition } from './portrait-transition.js';
import { normalizeBubbleStyle } from './bubble-themes.js';
import { classifyEmotionReaction, REACTION_DURATION_MS } from './pet-expression.js';

const STATIC_RENDERER_MODE = "static_portrait";
const LIVE2D_PENDING_MODE = "live2d_pending";
const DEFAULT_MOTION = "idle";
const VALID_MOTIONS = new Set([
  "idle",
  "thinking",
  "speaking",
  "click",
  "headpat",
  "dragging",
  "drag-release",
  "thrown",
  "land",
  "hit-wall",
  "jump"
]);
const REACTION_BLOCKED_MOTIONS = new Set(["dragging", "thrown", "click", "headpat", "jump"]);

export function createVisualRenderer({ stage, image, onImageLoadError, canIdle, onMotionUpdate, onIdleAnimationError } = {}) {
  let mode = STATIC_RENDERER_MODE;
  let characterLabel = "";
  let currentExpression = null;
  let pendingExpression = null;
  let expressionLoadToken = 0;
  let currentMotion = DEFAULT_MOTION;
  let reactionTimer = 0;
  const idleAnimation = createPortraitIdleAnimation({ stage, image, canIdle, onMotionUpdate, onError: onIdleAnimationError });
  const portraitTransition = createPortraitTransition({ image });

  bindImageState();
  setRendererMode(STATIC_RENDERER_MODE);
  setMotion(DEFAULT_MOTION);

  function setRendererMode(nextMode) {
    mode = nextMode === "live2d" ? LIVE2D_PENDING_MODE : STATIC_RENDERER_MODE;
    if (stage) {
      stage.dataset.visualRenderer = mode;
    }
    return mode;
  }

  function setCharacterLabel(label) {
    characterLabel = String(label || "").trim();
    if (image && characterLabel) {
      image.alt = characterLabel;
      image.title = characterLabel;
    }
    if (stage && characterLabel) {
      stage.setAttribute("aria-label", `${characterLabel} desktop pet`);
    }
  }

  function setExpression(entry, { force = false, react = true } = {}) {
    const next = normalizeExpressionEntry(entry);
    if (!next.url) return currentExpression;
    const previousId = currentExpression?.id || "";
    const sameEntry = (entry) => entry?.id === next.id && entry?.url === next.url;
    if (!force && sameEntry(pendingExpression)) return next;

    const token = ++expressionLoadToken;
    pendingExpression = null;
    idleAnimation.setExpression(null);
    if (!force && sameEntry(currentExpression) && image?.dataset.imageState === "ready") {
      if (stage) delete stage.dataset.expressionPending;
      idleAnimation.setExpression(currentExpression.idleBlink, {width:image.naturalWidth,height:image.naturalHeight});
      return currentExpression;
    }
    portraitTransition.finish();
    if (!image) {
      currentExpression = next;
      if (stage) {
        stage.dataset.expression = next.id;
      }
      return currentExpression;
    }
    const hasVisibleImage = image.dataset.imageState === "ready" && image.naturalWidth > 0;
    pendingExpression = next;

    image.alt = characterLabel || next.name || next.id;
    if (stage) {
      stage.dataset.expressionPending = next.id;
    }
    setImageState(hasVisibleImage ? "ready" : "loading");

    preloadImage(next.url)
      .then((probe) => {
        if (token !== expressionLoadToken) return;
        pendingExpression = null;
        currentExpression = next;
        portraitTransition.setImage(next.url);
        image.dataset.emotion = next.id;
        image.alt = characterLabel || next.name || next.id;
        if (stage) {
          stage.dataset.expression = next.id;
          delete stage.dataset.expressionPending;
        }
        setImageState("ready");
        idleAnimation.setExpression(next.idleBlink, {width:probe.naturalWidth,height:probe.naturalHeight});
        if (react && previousId && previousId !== next.id) {
          const reaction = classifyEmotionReaction(next.id);
          if (reaction) triggerReaction(reaction);
        }
      })
      .catch((error) => {
        if (token !== expressionLoadToken) return;
        pendingExpression = null;
        if (stage) {
          delete stage.dataset.expressionPending;
        }
        setImageState(hasVisibleImage ? "ready" : "error");
        if (hasVisibleImage) idleAnimation.setExpression(currentExpression?.idleBlink, {width:image.naturalWidth,height:image.naturalHeight});
        notifyImageLoadError(next, error);
      });

    return next;
  }

  function setMotion(motion, { restart = false } = {}) {
    const next = normalizeMotion(motion);
    if (REACTION_BLOCKED_MOTIONS.has(next)) {
      clearReaction();
    }
    if (restart && (next === "click" || next === "headpat") && stage?.dataset.motion === next) {
      stage.dataset.motion = DEFAULT_MOTION;
      void stage.offsetWidth;
    }
    currentMotion = next;
    if (stage) {
      stage.dataset.motion = next;
    }
    idleAnimation.sync();
    return currentMotion;
  }

  function clearReaction() {
    if (reactionTimer) {
      clearTimeout(reactionTimer);
      reactionTimer = 0;
    }
    if (stage) {
      delete stage.dataset.reaction;
    }
  }

  function triggerReaction(reaction) {
    const next = String(reaction || "").trim();
    const duration = REACTION_DURATION_MS[next];
    if (!stage || !duration) return false;
    if (REACTION_BLOCKED_MOTIONS.has(currentMotion) || stage.classList.contains("is-reaching")) {
      return false;
    }
    const reduced = stage.ownerDocument?.defaultView?.matchMedia?.("(prefers-reduced-motion: reduce)")?.matches;
    if (reduced) return false;
    if (reactionTimer) {
      clearTimeout(reactionTimer);
      reactionTimer = 0;
    }
    if (stage.dataset.reaction === next) {
      delete stage.dataset.reaction;
      void stage.offsetWidth;
    }
    stage.dataset.reaction = next;
    reactionTimer = setTimeout(() => {
      reactionTimer = 0;
      if (stage?.dataset.reaction === next) {
        delete stage.dataset.reaction;
      }
    }, duration);
    return true;
  }

  function bindImageState() {
    if (!image) return;
    setImageState(image.getAttribute("src") ? "loading" : "empty");
    image.addEventListener("load", handleImageLoad);
    image.addEventListener("error", handleImageError);
  }

  function handleImageLoad() { setImageState("ready"); idleAnimation.sync(); }
  function handleImageError() { setImageState("error"); }

  function clearExpression() {
    ++expressionLoadToken;
    clearReaction();
    portraitTransition.finish();
    idleAnimation.setExpression(null);
    currentExpression = null;
    pendingExpression = null;
    if (stage) {
      delete stage.dataset.expression;
      delete stage.dataset.expressionPending;
    }
    image?.removeAttribute("src");
    setImageState("empty");
  }

  function dispose() {
    ++expressionLoadToken;
    clearReaction();
    portraitTransition.dispose();
    idleAnimation.dispose();
    image?.removeEventListener("load", handleImageLoad);
    image?.removeEventListener("error", handleImageError);
  }

  function setImageState(state) {
    if (image) {
      image.dataset.imageState = state;
    }
    if (stage) {
      stage.dataset.imageState = state;
    }
  }

  function notifyImageLoadError(expression, error) {
    if (typeof onImageLoadError !== "function") return;
    onImageLoadError({
      expression: { ...expression },
      error
    });
  }

  function setLayout(layout) {
    if (!stage) return;
    portraitTransition.finish();
    if (!layout || typeof layout !== "object") {
      if (image) {
        image.style.transform = "";
        image.style.transformOrigin = "";
      }
      idleAnimation.setLayout();
      resetBubbleLayout(stage);
      delete stage.dataset.layoutApplied;
      return;
    }
    const portrait = layout.portrait || {};
    const bubble = layout.bubble || {};

    const scale = Number(portrait.scale ?? 1) || 1;
    const offX = Number(portrait.offset_x ?? 0) || 0;
    const offY = Number(portrait.offset_y ?? 0) || 0;

    if (image) {
      image.style.transform = `translate(${offX}px, ${offY}px) scale(${scale})`;
      image.style.transformOrigin = normalizeTransformOrigin(portrait.anchor);
    }
    idleAnimation.setLayout();

    applyBubbleLayout(stage, bubble);
    stage.dataset.layoutApplied = "true";
  }

  function getStatus() {
    return {
      mode,
      characterLabel,
      expression: currentExpression ? { ...currentExpression } : null,
      motion: currentMotion,
      portraitTransition: portraitTransition.getStatus(),
      idleAnimation: idleAnimation.getStatus(),
      live2dReady: false,
      capabilities: {
        expressionImages: true,
        cssMotion: true,
        live2d: false,
        lipSync: false,
        motionGroups: false
      }
    };
  }

  return {
    getStatus,
    setCharacterLabel,
    setExpression,
    setMotion,
    triggerReaction,
    clearReaction,
    setMusicMotion: idleAnimation.setMusic,
    syncIdleAnimation: idleAnimation.sync,
    setRendererMode,
    setLayout,
    clearExpression,
    dispose
  };
}

export function normalizeMotion(value) {
  const motion = String(value || "").trim();
  return VALID_MOTIONS.has(motion) ? motion : DEFAULT_MOTION;
}

function normalizeExpressionEntry(entry) {
  const source = entry && typeof entry === "object" ? entry : {};
  const id = String(source.id || source.name || "").trim();
  const name = String(source.name || source.id || id).trim();
  const url = String(source.url || source.path || "").trim();
  return { id, name, url, idleBlink: source.idleBlink || null };
}

function preloadImage(url) {
  return new Promise((resolve, reject) => {
    const probe = new Image();
    let settled = false;

    const cleanup = () => {
      probe.onload = null;
      probe.onerror = null;
    };
    const finish = () => {
      if (settled) return;
      if (probe.naturalWidth > 0 && probe.naturalHeight > 0) {
        settled = true;
        cleanup();
        resolve(probe);
        return;
      }
      fail(new Error("image_decoded_with_empty_size"));
    };
    const fail = (error) => {
      if (settled) return;
      settled = true;
      cleanup();
      reject(error instanceof Error ? error : new Error("image_load_failed"));
    };
    const decode = () => {
      if (typeof probe.decode === "function") {
        probe.decode().then(finish).catch(fail);
        return;
      }
      finish();
    };

    probe.decoding = "async";
    probe.onload = decode;
    probe.onerror = () => fail(new Error("image_load_failed"));
    probe.src = url;
    if (probe.complete) {
      window.queueMicrotask(decode);
    }
  });
}

function normalizeTransformOrigin(value) {
  const origin = String(value || "").trim().replace(/_/g, " ");
  return origin || "bottom center";
}

function applyBubbleLayout(stage, bubble) {
  const source = bubble && typeof bubble === "object" ? bubble : {};
  const anchorX = normalizeUnit(source.anchor_x, 0.5);
  const anchorY = normalizeUnit(source.anchor_y, 0.12);
  const maxWidth = normalizePx(source.max_width, 300, 160, 520);
  const style = normalizeBubbleStyle(source.style || source.theme);

  stage.style.setProperty("--bubble-anchor-x", `${anchorX * 100}%`);
  stage.style.setProperty("--bubble-anchor-y", `${anchorY * 100}%`);
  stage.style.setProperty("--bubble-max-width", `${maxWidth}px`);
  stage.dataset.bubbleStyle = style;
  stage.dataset.bubbleSide = anchorX >= 0.5 ? "left" : "right";
}

function resetBubbleLayout(stage) {
  stage.style.removeProperty("--bubble-anchor-x");
  stage.style.removeProperty("--bubble-anchor-y");
  stage.style.removeProperty("--bubble-max-width");
  delete stage.dataset.bubbleStyle;
  delete stage.dataset.bubbleSide;
}

function normalizeUnit(value, fallback) {
  const next = Number(value);
  if (!Number.isFinite(next)) return fallback;
  return Math.min(1, Math.max(0, next));
}

function normalizePx(value, fallback, min, max) {
  const next = Number(value);
  if (!Number.isFinite(next)) return fallback;
  return Math.min(max, Math.max(min, next));
}
