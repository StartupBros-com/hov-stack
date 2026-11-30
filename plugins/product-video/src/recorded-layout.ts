import type {
  RecordedClipScene,
  RecordedResolvedManifest,
} from './recorded-contracts';

export type Rect = { x: number; y: number; width: number; height: number };

export type RecordedClipLayout = {
  /** The exact pixels the primary video occupies (aspect preserved, centred). */
  primary: Rect;
  /** Bezel or panel drawn around the primary video. */
  primaryFrame: Rect;
  secondary?: Rect;
  secondaryFrame?: Rect;
  /** Where captions are drawn. */
  captionBand: Rect;
  headingBand?: Rect;
  labelBands?: { primary?: Rect; secondary?: Rect };
  /** Regions drawn over the video that a pixel comparison must ignore. */
  overlayRects: Rect[];
};

type Canvas = RecordedResolvedManifest['canvas'];
type LayoutSource = Pick<
  RecordedResolvedManifest['sources'][number],
  'id' | 'width' | 'height' | 'label'
>;

/** Designs are authored at 1080 px high and scaled by `height / 1080`. */
export function getRecordedScale(canvasHeight: number) {
  return canvasHeight / 1_080;
}

/** Minimum text sizes at 1080p; callers scale them by `getRecordedScale`. */
export const recordedTextSizes = {
  caption: 56,
  /** Floor a long caption shrinks to: today's size before the larger default. */
  captionMin: 34,
  label: 28,
  heading: 44,
  cardTitle: 168,
  /** Floor a long card title shrinks to; below this it wraps instead. */
  cardTitleMin: 84,
  closingTitle: 144,
  cardLine: 40,
  cardStatement: 64,
  cardStatementMin: 40,
  cardBullet: 40,
  cardBulletMin: 28,
  cardNote: 28,
  eyebrow: 30,
} as const;

/** Caption panel metrics at 1080p. */
export const recordedCaptionPanel = {
  paddingX: 36,
  paddingY: 24,
  lineHeight: 1.2,
  maxLines: 2,
  /** Tallest the band has to be: two lines at the default size plus padding. */
  bandHeight: 188,
} as const;

/** Horizontal padding of a card at 1080p. */
export const recordedCardPaddingX = 160;

export const recordedFontStack =
  'Inter, "Helvetica Neue", Arial, "DejaVu Sans", "Noto Color Emoji", sans-serif';

const safeInsetFraction = 0.05;

/**
 * Largest contain-fit of a source inside `bounds`. The limiting side is exact
 * and the other is rounded, so the aspect ratio is off by under one pixel on
 * the shorter side. The result is centred inside `bounds`.
 */
export function fitContain(
  bounds: Rect,
  source: { width: number; height: number },
): Rect {
  const widthLimited =
    bounds.width * source.height <= bounds.height * source.width;
  let width: number;
  let height: number;
  if (widthLimited) {
    width = bounds.width;
    height = Math.max(1, Math.round((width * source.height) / source.width));
  } else {
    height = bounds.height;
    width = Math.max(1, Math.round((height * source.width) / source.height));
  }
  return {
    x: bounds.x + Math.floor((bounds.width - width) / 2),
    y: bounds.y + Math.floor((bounds.height - height) / 2),
    width,
    height,
  };
}

export function rectsIntersect(a: Rect, b: Rect) {
  return (
    a.x < b.x + b.width &&
    b.x < a.x + a.width &&
    a.y < b.y + b.height &&
    b.y < a.y + a.height
  );
}

export function rectInside(inner: Rect, outer: Rect) {
  return (
    inner.x >= outer.x &&
    inner.y >= outer.y &&
    inner.x + inner.width <= outer.x + outer.width &&
    inner.y + inner.height <= outer.y + outer.height
  );
}

function findSource(sources: readonly LayoutSource[], id: string) {
  const source = sources.find((candidate) => candidate.id === id);
  if (!source) {
    throw new Error(`Layout references unknown source "${id}"`);
  }
  return source;
}

export function getRecordedClipLayout({
  canvas,
  scene,
  sources,
}: {
  canvas: Pick<Canvas, 'width' | 'height'>;
  scene: Pick<
    RecordedClipScene,
    'layout' | 'heading' | 'primary' | 'secondary'
  >;
  sources: readonly LayoutSource[];
}): RecordedClipLayout {
  const s = getRecordedScale(canvas.height);
  const scaled = (value: number) => Math.round(value * s);
  const canvasRect: Rect = {
    x: 0,
    y: 0,
    width: canvas.width,
    height: canvas.height,
  };
  const insetX = Math.round(canvas.width * safeInsetFraction);
  const insetY = Math.round(canvas.height * safeInsetFraction);
  const safe: Rect = {
    x: insetX,
    y: insetY,
    width: canvas.width - 2 * insetX,
    height: canvas.height - 2 * insetY,
  };
  const primarySource = findSource(sources, scene.primary.source);
  const captionHeight = scaled(recordedCaptionPanel.bandHeight);
  const captionBand: Rect = {
    x: safe.x,
    y: safe.y + safe.height - captionHeight,
    width: safe.width,
    height: captionHeight,
  };
  const gap = scaled(16);

  if (scene.layout === 'full') {
    const primary = fitContain(canvasRect, primarySource);
    const headingBand = scene.heading
      ? {
          x: safe.x,
          y: safe.y,
          width: Math.round(safe.width * 0.6),
          height: scaled(64),
        }
      : undefined;
    return {
      primary,
      primaryFrame: canvasRect,
      captionBand,
      ...(headingBand ? { headingBand } : {}),
      overlayRects: [captionBand, ...(headingBand ? [headingBand] : [])],
    };
  }

  const headingBand = scene.heading
    ? {
        x: safe.x,
        y: safe.y,
        width: safe.width,
        height: scaled(88),
      }
    : undefined;
  const regionTop = headingBand
    ? headingBand.y + headingBand.height + gap
    : safe.y;
  const region: Rect = {
    x: safe.x,
    y: regionTop,
    width: safe.width,
    height: captionBand.y - gap - regionTop,
  };

  if (scene.layout === 'device') {
    const padding = scaled(20);
    const inner: Rect = {
      x: region.x + padding,
      y: region.y + padding,
      width: region.width - 2 * padding,
      height: region.height - 2 * padding,
    };
    return {
      primary: fitContain(inner, primarySource),
      primaryFrame: region,
      captionBand,
      ...(headingBand ? { headingBand } : {}),
      overlayRects: [],
    };
  }

  if (!scene.secondary) {
    throw new Error('The split layout requires a secondary clip reference');
  }
  const secondarySource = findSource(sources, scene.secondary.source);
  const panelGap = scaled(48);
  const panelWidth = Math.floor((region.width - panelGap) / 2);
  const primaryFrame: Rect = { ...region, width: panelWidth };
  const secondaryFrame: Rect = {
    ...region,
    x: region.x + panelWidth + panelGap,
    width: panelWidth,
  };
  const labelHeight = scaled(52);
  const padding = scaled(20);
  const videoBounds = (frame: Rect): Rect => ({
    x: frame.x + padding,
    y: frame.y + labelHeight,
    width: frame.width - 2 * padding,
    height: frame.height - labelHeight - padding,
  });
  const labelBand = (frame: Rect): Rect => ({
    x: frame.x,
    y: frame.y,
    width: frame.width,
    height: labelHeight,
  });
  const labelBands = {
    ...(primarySource.label ? { primary: labelBand(primaryFrame) } : {}),
    ...(secondarySource.label ? { secondary: labelBand(secondaryFrame) } : {}),
  };
  return {
    primary: fitContain(videoBounds(primaryFrame), primarySource),
    primaryFrame,
    secondary: fitContain(videoBounds(secondaryFrame), secondarySource),
    secondaryFrame,
    captionBand,
    ...(headingBand ? { headingBand } : {}),
    ...(Object.keys(labelBands).length > 0 ? { labelBands } : {}),
    overlayRects: [],
  };
}

/** A rect as fractions of the canvas, for cropping an image of the frame. */
export function rectToFrameBand(
  rect: Rect,
  canvas: Pick<Canvas, 'width' | 'height'>,
) {
  return {
    x: rect.x / canvas.width,
    y: rect.y / canvas.height,
    width: rect.width / canvas.width,
    height: rect.height / canvas.height,
  };
}

/** Width of one character in em for the bold UI font stack; deliberately on the wide side. */
function characterWidthEm(character: string) {
  if (" .,:;'|!ijl".includes(character)) return 0.32;
  if ('()[]-ftrI"`'.includes(character)) return 0.4;
  if ('mwMW@%'.includes(character)) return 0.92;
  if (character >= 'A' && character <= 'Z') return 0.7;
  if (character >= '0' && character <= '9') return 0.62;
  if ((character.codePointAt(0) ?? 0) > 0x2000) return 1.1;
  return 0.58;
}

/** Estimated rendered width of one line of text, in the unit of `fontSize`. */
export function estimateTextWidth(text: string, fontSize: number) {
  let em = 0;
  for (const character of text) {
    em += characterWidthEm(character);
  }
  return em * fontSize;
}

/** Lines `text` wraps to inside `width` (greedy by word; `\n` forces a break). */
export function estimateWrappedLines(
  text: string,
  fontSize: number,
  width: number,
) {
  const space = estimateTextWidth(' ', fontSize);
  let lines = 0;
  for (const paragraph of text.split('\n')) {
    let used = 0;
    let paragraphLines = 1;
    for (const word of paragraph.split(/\s+/u).filter(Boolean)) {
      const wordWidth = estimateTextWidth(word, fontSize);
      if (used === 0) {
        used = wordWidth;
      } else if (used + space + wordWidth <= width) {
        used += space + wordWidth;
      } else {
        paragraphLines += 1;
        used = wordWidth;
      }
      if (wordWidth > width) {
        // A word wider than the line breaks anywhere.
        paragraphLines += Math.ceil(wordWidth / width) - 1;
        used = wordWidth % width;
      }
    }
    lines += paragraphLines;
  }
  return lines;
}

export type TextFit = {
  /** Font size at 1080p; callers scale it by `getRecordedScale`. */
  fontSize: number;
  /** Estimated total lines at that size. */
  lines: number;
  /** True when even `minSize` needs more than `maxLines`, so the text wraps further. */
  overflow: boolean;
};

/**
 * Largest size in `[minSize, maxSize]` (1080p units, in steps of 2) at which
 * `texts` wrap to at most `maxLines` lines in total inside `width`. When even
 * `minSize` needs more, `minSize` is kept and `overflow` says so.
 */
export function fitTextSize({
  texts,
  width,
  maxSize,
  minSize,
  maxLines,
}: {
  texts: readonly string[];
  width: number;
  maxSize: number;
  minSize: number;
  maxLines: number;
}): TextFit {
  const linesAt = (size: number) =>
    texts.reduce(
      (total, text) => total + estimateWrappedLines(text, size, width),
      0,
    );
  for (let size = maxSize; size > minSize; size -= 2) {
    const lines = linesAt(size);
    if (lines <= maxLines) {
      return { fontSize: size, lines, overflow: false };
    }
  }
  const lines = linesAt(minSize);
  return { fontSize: minSize, lines, overflow: lines > maxLines };
}

/** Content width of a card at 1080p units, for any canvas aspect. */
export function getRecordedCardContentWidth(
  canvas: Pick<Canvas, 'width' | 'height'>,
) {
  return (
    canvas.width / getRecordedScale(canvas.height) - 2 * recordedCardPaddingX
  );
}

/** A card title: two lines at most, shrinking to the floor, then wrapping. */
export function fitRecordedCardTitle(
  title: string,
  canvas: Pick<Canvas, 'width' | 'height'>,
  { maxSize, maxLines }: { maxSize: number; maxLines: number } = {
    maxSize: recordedTextSizes.cardTitle,
    maxLines: 2,
  },
) {
  return fitTextSize({
    texts: [title],
    width: getRecordedCardContentWidth(canvas),
    maxSize,
    minSize: recordedTextSizes.cardTitleMin,
    maxLines,
  });
}

/**
 * A caption: two lines at most at the default size, shrinking to the floor.
 * Text that still needs a third line at the floor keeps the floor; the band
 * holds three floor-size lines, so nothing is clipped.
 */
export function fitRecordedCaption(
  text: string,
  canvas: Pick<Canvas, 'width' | 'height'>,
) {
  const scale = getRecordedScale(canvas.height);
  const bandWidth =
    canvas.width - 2 * Math.round(canvas.width * safeInsetFraction);
  return fitTextSize({
    texts: [text],
    width: bandWidth / scale - 2 * recordedCaptionPanel.paddingX,
    maxSize: recordedTextSizes.caption,
    minSize: recordedTextSizes.captionMin,
    maxLines: recordedCaptionPanel.maxLines,
  });
}

/** Split `text` around `emphasis`; undefined when it does not occur exactly once. */
export function splitEmphasis(text: string, emphasis: string | undefined) {
  if (!emphasis) return undefined;
  const index = text.indexOf(emphasis);
  if (index === -1) return undefined;
  return {
    before: text.slice(0, index),
    accent: emphasis,
    after: text.slice(index + emphasis.length),
  };
}
