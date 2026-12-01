import type { CSSProperties } from 'react';

import {
  AbsoluteFill,
  Audio,
  Easing,
  OffthreadVideo,
  Sequence,
  interpolate,
  staticFile,
  useCurrentFrame,
} from 'remotion';

import type {
  RecordedCardScene,
  RecordedClipReference,
  RecordedClipScene,
  RecordedResolvedManifest,
} from './recorded-contracts';
import {
  type Rect,
  fitRecordedCaption,
  fitRecordedCardTitle,
  fitTextSize,
  getRecordedCardContentWidth,
  getRecordedClipLayout,
  getRecordedScale,
  recordedCaptionPanel,
  recordedCardPaddingX,
  recordedFontStack,
  recordedTextSizes,
  splitEmphasis,
} from './recorded-layout';
import { buildMusicGain, defaultMusicDuckDb } from './music-mix';
import { getActiveRecordedCaptions } from './recorded-timeline';

export type RecordedTourProps = {
  manifest: RecordedResolvedManifest;
};

type Theme = RecordedResolvedManifest['theme'];

const cardEnterFrames = 12;

function rectStyle(rect: Rect): CSSProperties {
  return {
    height: rect.height,
    left: rect.x,
    position: 'absolute',
    top: rect.y,
    width: rect.width,
  };
}

function Emphasized({
  accent,
  emphasis,
  text,
}: {
  accent: string;
  emphasis: string | undefined;
  text: string;
}) {
  const parts = splitEmphasis(text, emphasis);
  if (!parts) {
    return <>{text}</>;
  }
  return (
    <>
      {parts.before}
      <span style={{ color: accent }}>{parts.accent}</span>
      {parts.after}
    </>
  );
}

function CardScene({
  canvas,
  scene,
  theme,
}: {
  canvas: RecordedResolvedManifest['canvas'];
  scene: RecordedCardScene;
  theme: Theme;
}) {
  const frame = useCurrentFrame();
  const s = getRecordedScale(canvas.height);
  const centered = scene.align === 'center';
  // Opacity is 1 on every frame, so a cut that opens or ends on a card shows
  // content; only a short rise settles it into place.
  const enter = interpolate(frame, [0, cardEnterFrames], [0, 1], {
    easing: Easing.out(Easing.cubic),
    extrapolateLeft: 'clamp',
    extrapolateRight: 'clamp',
  });
  const translate = interpolate(enter, [0, 1], [16 * s, 0]);
  const closing = scene.statement.length > 0 || scene.note !== undefined;
  const contentWidth = getRecordedCardContentWidth(canvas);
  const title = fitRecordedCardTitle(
    scene.title,
    canvas,
    closing
      ? { maxLines: 1, maxSize: recordedTextSizes.closingTitle }
      : { maxLines: 2, maxSize: recordedTextSizes.cardTitle },
  );
  const statement = fitTextSize({
    texts: scene.statement,
    width: contentWidth,
    maxSize: recordedTextSizes.cardStatement,
    minSize: recordedTextSizes.cardStatementMin,
    maxLines: 4,
  });
  const bullets = fitTextSize({
    texts: scene.lines,
    width: contentWidth - 48,
    maxSize: recordedTextSizes.cardBullet,
    minSize: recordedTextSizes.cardBulletMin,
    maxLines: 8,
  });
  const lineSize = closing ? bullets.fontSize : recordedTextSizes.cardLine;
  const lineAlign = centered ? 'center' : 'flex-start';
  const lineEmphasis = scene.statement.length > 0 ? undefined : scene.emphasis;
  const paddingX = Math.round(recordedCardPaddingX * s);

  return (
    <AbsoluteFill
      style={{
        background: theme.background,
        color: theme.foreground,
        fontFamily: recordedFontStack,
        padding: `0 ${paddingX}px`,
        textAlign: centered ? 'center' : 'left',
      }}
    >
      <div
        style={{
          alignItems: lineAlign,
          display: 'flex',
          flexDirection: 'column',
          gap: Math.round((closing ? 36 : 24) * s),
          height: '100%',
          justifyContent: closing ? 'flex-start' : 'center',
          paddingTop: closing ? Math.round(112 * s) : 0,
          transform: `translateY(${translate}px)`,
        }}
      >
        {closing ? (
          <div
            style={{
              background: theme.accent,
              borderRadius: 3 * s,
              height: 6 * s,
              width: 96 * s,
            }}
          />
        ) : null}
        {!closing && scene.eyebrow ? (
          <div
            style={{
              color: theme.muted,
              fontSize: recordedTextSizes.eyebrow * s,
              fontWeight: 600,
            }}
          >
            {scene.eyebrow}
          </div>
        ) : null}
        <div
          style={{
            fontSize: title.fontSize * s,
            fontWeight: 750,
            letterSpacing: -0.02 * title.fontSize * s,
            lineHeight: 1.05,
          }}
        >
          {scene.title}
        </div>
        {scene.statement.length > 0 ? (
          <div
            style={{
              fontSize: statement.fontSize * s,
              fontWeight: 700,
              lineHeight: 1.15,
              marginTop: Math.round(24 * s),
            }}
          >
            {scene.statement.map((line, index) => (
              <div key={index}>
                <Emphasized
                  accent={theme.accent}
                  emphasis={scene.emphasis}
                  text={line}
                />
              </div>
            ))}
          </div>
        ) : null}
        {scene.lines.length > 0 ? (
          <div
            style={{
              alignItems: lineAlign,
              display: 'flex',
              flexDirection: 'column',
              gap: Math.round((closing ? 24 : 12) * s),
              marginTop: Math.round((closing ? 24 : 12) * s),
            }}
          >
            {scene.lines.map((line, index) => (
              <div
                key={index}
                style={{
                  alignItems: 'center',
                  color: closing ? theme.foreground : theme.muted,
                  display: 'flex',
                  fontSize: lineSize * s,
                  gap: Math.round(24 * s),
                  lineHeight: 1.3,
                }}
              >
                {closing ? (
                  <span
                    style={{
                      background: theme.accent,
                      borderRadius: '50%',
                      flexShrink: 0,
                      height: 14 * s,
                      width: 14 * s,
                    }}
                  />
                ) : null}
                <span>
                  <Emphasized
                    accent={theme.accent}
                    emphasis={lineEmphasis}
                    text={line}
                  />
                </span>
              </div>
            ))}
          </div>
        ) : null}
      </div>
      {scene.note ? (
        <div
          style={{
            bottom: Math.round(84 * s),
            color: theme.muted,
            fontSize: recordedTextSizes.cardNote * s,
            left: paddingX,
            lineHeight: 1.3,
            position: 'absolute',
            right: paddingX,
            textAlign: centered ? 'center' : 'left',
          }}
        >
          {scene.note}
        </div>
      ) : null}
    </AbsoluteFill>
  );
}

function VideoLayer({
  asset,
  rect,
  reference,
}: {
  asset: string;
  rect: Rect;
  reference: RecordedClipReference;
}) {
  return (
    <OffthreadVideo
      muted
      playbackRate={reference.playbackRate}
      src={staticFile(asset)}
      style={{ ...rectStyle(rect), objectFit: 'fill' }}
      trimBefore={reference.startFrame}
    />
  );
}

function Panel({ rect, s, theme }: { rect: Rect; s: number; theme: Theme }) {
  return (
    <div
      style={{
        ...rectStyle(rect),
        background: theme.surface,
        border: `${Math.max(1, Math.round(2 * s))}px solid ${theme.muted}40`,
        borderRadius: 40 * s,
        boxShadow: `0 ${Math.round(24 * s)}px ${Math.round(60 * s)}px rgba(0, 0, 0, 0.4)`,
        boxSizing: 'border-box',
      }}
    />
  );
}

function ClipScene({
  manifest,
  scene,
}: {
  manifest: RecordedResolvedManifest;
  scene: RecordedClipScene;
}) {
  const frame = useCurrentFrame();
  const { canvas, theme } = manifest;
  const s = getRecordedScale(canvas.height);
  const layout = getRecordedClipLayout({
    canvas,
    scene,
    sources: manifest.sources,
  });
  const sourceFor = (id: string) =>
    manifest.sources.find((source) => source.id === id);
  const primarySource = sourceFor(scene.primary.source);
  const secondarySource = scene.secondary
    ? sourceFor(scene.secondary.source)
    : undefined;
  if (!primarySource) {
    throw new Error(`Unknown source ${scene.primary.source}`);
  }
  const outputTimeMs = ((scene.fromFrame + frame) * 1_000) / canvas.fps;
  const activeCaptions = getActiveRecordedCaptions(
    manifest.captions,
    scene.id,
    outputTimeMs,
  );
  const isFull = scene.layout === 'full';
  const labelStyle = (rect: Rect): CSSProperties => ({
    ...rectStyle(rect),
    alignItems: 'center',
    boxSizing: 'border-box',
    color: theme.muted,
    display: 'flex',
    fontFamily: recordedFontStack,
    fontSize: recordedTextSizes.label * s,
    fontWeight: 600,
    justifyContent: 'center',
    overflow: 'hidden',
    padding: `0 ${Math.round(24 * s)}px`,
    whiteSpace: 'nowrap',
  });

  return (
    <AbsoluteFill style={{ background: theme.background, overflow: 'hidden' }}>
      {isFull ? null : <Panel rect={layout.primaryFrame} s={s} theme={theme} />}
      {layout.secondaryFrame ? (
        <Panel rect={layout.secondaryFrame} s={s} theme={theme} />
      ) : null}

      <VideoLayer
        asset={primarySource.asset}
        rect={layout.primary}
        reference={scene.primary}
      />
      {layout.secondary && scene.secondary && secondarySource ? (
        <VideoLayer
          asset={secondarySource.asset}
          rect={layout.secondary}
          reference={scene.secondary}
        />
      ) : null}

      {layout.labelBands?.primary && primarySource.label ? (
        <div style={labelStyle(layout.labelBands.primary)}>
          {primarySource.label}
        </div>
      ) : null}
      {layout.labelBands?.secondary && secondarySource?.label ? (
        <div style={labelStyle(layout.labelBands.secondary)}>
          {secondarySource.label}
        </div>
      ) : null}

      {layout.headingBand && scene.heading ? (
        <div
          style={{
            ...rectStyle(layout.headingBand),
            alignItems: 'center',
            display: 'flex',
            fontFamily: recordedFontStack,
            justifyContent: isFull ? 'flex-start' : 'center',
          }}
        >
          <div
            style={{
              background: isFull ? `${theme.captionBackground}f5` : undefined,
              borderRadius: 16 * s,
              color: theme.foreground,
              fontSize: recordedTextSizes.heading * s,
              fontWeight: 700,
              maxWidth: '100%',
              overflow: 'hidden',
              padding: isFull ? `0 ${Math.round(20 * s)}px` : undefined,
              whiteSpace: 'nowrap',
            }}
          >
            {scene.heading}
          </div>
        </div>
      ) : null}

      {activeCaptions.length > 0 ? (
        <div
          style={{
            ...rectStyle(layout.captionBand),
            alignItems: 'center',
            background: `${theme.captionBackground}f5`,
            borderRadius: 30 * s,
            boxShadow: '0 10px 28px rgba(0, 0, 0, 0.35)',
            boxSizing: 'border-box',
            color: theme.captionForeground,
            display: 'flex',
            fontFamily: recordedFontStack,
            fontWeight: 650,
            lineHeight: recordedCaptionPanel.lineHeight,
            overflow: 'hidden',
            overflowWrap: 'anywhere',
            padding: `${Math.round(recordedCaptionPanel.paddingY * s)}px ${Math.round(recordedCaptionPanel.paddingX * s)}px`,
            textAlign: 'left',
            whiteSpace: 'pre-line',
          }}
        >
          {/* Captions never overlap, so exactly one line is active. */}
          <div
            style={{
              fontSize:
                fitRecordedCaption(activeCaptions[0]!.text, canvas).fontSize *
                s,
            }}
          >
            {activeCaptions[0]!.text}
          </div>
        </div>
      ) : null}
    </AbsoluteFill>
  );
}

export function RecordedTour({ manifest }: RecordedTourProps) {
  const speechFrames = manifest.audio
    .filter((track) => track.role === 'narration')
    .flatMap((track) => track.speechFrames ?? []);
  return (
    <AbsoluteFill style={{ background: manifest.theme.background }}>
      {manifest.scenes.map((scene) => (
        <Sequence
          key={scene.id}
          durationInFrames={scene.durationFrames}
          from={scene.fromFrame}
          name={scene.id}
        >
          {scene.kind === 'card' ? (
            <CardScene
              canvas={manifest.canvas}
              scene={scene}
              theme={manifest.theme}
            />
          ) : (
            <ClipScene manifest={manifest} scene={scene} />
          )}
        </Sequence>
      ))}
      {manifest.audio.map((track) => {
        if (track.role !== 'music') {
          return (
            <Sequence
              key={track.id}
              from={track.atFrame}
              name={`audio-${track.id}`}
            >
              <Audio src={staticFile(track.asset)} volume={track.volume} />
            </Sequence>
          );
        }
        const durationFrames = Math.max(
          1,
          Math.round((track.durationMs * manifest.canvas.fps) / 1_000),
        );
        return (
          <Sequence
            key={track.id}
            durationInFrames={durationFrames}
            from={track.atFrame}
            name={`audio-${track.id}`}
          >
            <Audio
              src={staticFile(track.asset)}
              volume={buildMusicGain({
                atFrame: track.atFrame,
                duckDb: track.duckDb ?? defaultMusicDuckDb,
                durationFrames,
                fps: manifest.canvas.fps,
                speechFrames,
                volume: track.volume,
              })}
            />
          </Sequence>
        );
      })}
    </AbsoluteFill>
  );
}
