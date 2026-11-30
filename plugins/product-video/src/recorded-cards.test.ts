import assert from 'node:assert/strict';
import { test } from 'node:test';

import {
  type RecordedCaptionCue,
  getCardEmphasisProblem,
  parseRecordedPlan,
  parseRecordedResolvedManifest,
} from './recorded-contracts';
import {
  type Rect,
  estimateWrappedLines,
  fitRecordedCaption,
  fitRecordedCardTitle,
  fitTextSize,
  getRecordedClipLayout,
  getRecordedScale,
  recordedCaptionPanel,
  recordedTextSizes,
  rectInside,
  splitEmphasis,
} from './recorded-layout';
import { resolvePlanScenes } from './recorded-prepare';
import {
  sampleManifest,
  sampleManifestJson,
  samplePlan,
  samplePlanJson,
} from './recorded-test-support';
import { closeShortCaptionGaps } from './recorded-timeline';

type Json = Record<string, any>; // eslint-disable-line @typescript-eslint/no-explicit-any

function planWithCard(change: (card: Json) => void) {
  const value = samplePlanJson() as Json;
  change(value.scenes.at(-1));
  return value;
}

const canvas1080 = { width: 1920, height: 1080 };
const canvas720 = { width: 1280, height: 720 };

// Schema

test('card schema: every new field is optional and old cards parse unchanged', () => {
  const value = samplePlanJson() as Json;
  value.scenes[0] = {
    kind: 'card',
    id: 'title',
    durationMs: 2_000,
    title: 'Old card',
    lines: ['one line'],
  };
  const parsed = parseRecordedPlan(value);
  const card = parsed.scenes[0];
  assert.ok(card && card.kind === 'card');
  assert.deepEqual(card.statement, []);
  assert.equal(card.emphasis, undefined);
  assert.equal(card.note, undefined);
  assert.equal(card.align, 'left');
  assert.deepEqual(card.lines, ['one line']);
});

test('card schema: an old resolved manifest without the new fields parses', () => {
  const value = sampleManifestJson() as Json;
  for (const scene of value.scenes) {
    if (scene.kind === 'card') {
      delete scene.statement;
      delete scene.align;
      delete scene.emphasis;
      delete scene.note;
    }
  }
  const parsed = parseRecordedResolvedManifest(value);
  const card = parsed.scenes[0];
  assert.ok(card && card.kind === 'card');
  assert.deepEqual(card.statement, []);
  assert.equal(card.align, 'left');
});

test('card schema: statement holds at most three lines of 120 characters', () => {
  assert.doesNotThrow(() =>
    parseRecordedPlan(
      planWithCard((card) => {
        card.statement = ['a', 'b', 'c'];
        delete card.emphasis;
      }),
    ),
  );
  assert.throws(
    () =>
      parseRecordedPlan(
        planWithCard((card) => {
          card.statement = ['a', 'b', 'c', 'd'];
          delete card.emphasis;
        }),
      ),
    /statement/,
  );
  assert.throws(
    () =>
      parseRecordedPlan(
        planWithCard((card) => {
          card.statement = ['x'.repeat(121)];
          delete card.emphasis;
        }),
      ),
    /statement\.0/,
  );
});

test('card schema: note and emphasis are bounded plain text, align is left or center', () => {
  assert.throws(
    () =>
      parseRecordedPlan(
        planWithCard((card) => {
          card.note = 'n'.repeat(161);
        }),
      ),
    /note/,
  );
  assert.throws(
    () =>
      parseRecordedPlan(
        planWithCard((card) => {
          card.note = 'a <b>tag</b>';
        }),
      ),
    /note/,
  );
  assert.throws(
    () =>
      parseRecordedPlan(
        planWithCard((card) => {
          card.emphasis = 'e'.repeat(81);
        }),
      ),
    /emphasis/,
  );
  assert.throws(
    () =>
      parseRecordedPlan(
        planWithCard((card) => {
          card.align = 'right';
        }),
      ),
    /align/,
  );
  const centered = parseRecordedPlan(
    planWithCard((card) => {
      card.align = 'center';
    }),
  );
  const card = centered.scenes.at(-1);
  assert.ok(card && card.kind === 'card');
  assert.equal(card.align, 'center');
});

test('card schema: emphasis must occur in exactly one statement line', () => {
  assert.doesNotThrow(() => parseRecordedPlan(samplePlanJson()));
  assert.throws(
    () =>
      parseRecordedPlan(
        planWithCard((card) => {
          card.emphasis = 'a phrase nobody wrote';
        }),
      ),
    /emphasis "a phrase nobody wrote" does not occur in any statement line/,
  );
  assert.throws(
    () =>
      parseRecordedPlan(
        planWithCard((card) => {
          card.statement = [
            'Every scene is checked.',
            'Every frame is checked.',
          ];
          card.emphasis = 'is checked';
        }),
      ),
    /emphasis "is checked" occurs 2 times in the statement lines/,
  );
});

test('card schema: without a statement the emphasis is looked up in lines', () => {
  const card = (change: (value: Json) => void) =>
    planWithCard((value) => {
      value.statement = [];
      change(value);
    });
  assert.doesNotThrow(() =>
    parseRecordedPlan(
      card((value) => {
        value.lines = ['One short line.', 'A line with the key phrase in it.'];
        value.emphasis = 'key phrase';
      }),
    ),
  );
  assert.throws(
    () =>
      parseRecordedPlan(
        card((value) => {
          value.lines = ['One line.', 'Another line.'];
          value.emphasis = 'absent';
        }),
      ),
    /emphasis "absent" does not occur in any lines line/,
  );
  assert.throws(
    () =>
      parseRecordedPlan(
        card((value) => {
          value.lines = ['same words here', 'same words there'];
          value.emphasis = 'same words';
        }),
      ),
    /occurs 2 times in the lines lines/,
  );
});

test('card schema: the resolved manifest refuses a bad emphasis too', () => {
  const value = sampleManifestJson() as Json;
  value.scenes.at(-1).emphasis = 'missing words';
  assert.throws(
    () => parseRecordedResolvedManifest(value),
    /emphasis "missing words" does not occur/,
  );
});

test('getCardEmphasisProblem is silent without an emphasis', () => {
  assert.equal(
    getCardEmphasisProblem({ statement: ['a'], lines: ['b'] }),
    undefined,
  );
});

// Prepare copies the fields

test('prepare copies the card fields into the resolved scenes', () => {
  const scenes = resolvePlanScenes(samplePlan());
  const close = scenes.at(-1);
  assert.ok(close && close.kind === 'card');
  assert.deepEqual(close.statement, [
    'Every scene is checked.',
    'Every frame is measured.',
    'Nothing leaves this machine.',
  ]);
  assert.equal(close.emphasis, 'this machine');
  assert.equal(
    close.note,
    'Synthetic media only. Nothing here is a real product.',
  );
  assert.equal(close.align, 'left');
  const title = scenes[0];
  assert.ok(title && title.kind === 'card');
  assert.deepEqual(title.statement, []);
  assert.equal('emphasis' in title, false);
  assert.equal('note' in title, false);
  // The result is a valid resolved manifest scene.
  assert.doesNotThrow(() => sampleManifest());
});

// Emphasis spans

test('emphasis splits a line into before, accent and after', () => {
  assert.deepEqual(
    splitEmphasis('Nothing leaves this machine today.', 'this machine'),
    { before: 'Nothing leaves ', accent: 'this machine', after: ' today.' },
  );
  assert.deepEqual(splitEmphasis('Whole line', 'Whole line'), {
    before: '',
    accent: 'Whole line',
    after: '',
  });
  assert.equal(splitEmphasis('No match here', 'absent'), undefined);
  assert.equal(splitEmphasis('No emphasis set', undefined), undefined);
});

// Title fitting

test('title fitting: a short title keeps 168 and a long one shrinks, never below 84', () => {
  const short = fitRecordedCardTitle('Quick tour', canvas1080);
  assert.equal(short.fontSize, recordedTextSizes.cardTitle);
  assert.equal(short.fontSize, 168);
  assert.equal(short.lines, 1);

  const long = fitRecordedCardTitle(
    'A neutral walkthrough that checks every scene of the recorded tour',
    canvas1080,
  );
  assert.ok(long.fontSize < 168 && long.fontSize >= 84, String(long.fontSize));
  assert.ok(long.lines <= 2);
  assert.equal(long.overflow, false);

  // Eighty characters cannot fit two lines at 84: keep 84 and wrap further.
  const longest = fitRecordedCardTitle(
    'W'.repeat(40) + ' ' + 'w'.repeat(39),
    canvas1080,
  );
  assert.equal(longest.fontSize, 84);
  assert.ok(longest.lines > 2);
  assert.equal(longest.overflow, true);
});

test('title fitting follows the content width, not the pixel size', () => {
  const title =
    'A neutral walkthrough that checks every scene of the recorded tour';
  assert.equal(
    fitRecordedCardTitle(title, canvas720).fontSize,
    fitRecordedCardTitle(title, canvas1080).fontSize,
  );
  const narrow = fitRecordedCardTitle(title, { width: 1080, height: 1920 });
  assert.ok(
    narrow.fontSize <= fitRecordedCardTitle(title, canvas1080).fontSize,
  );
});

test('fitTextSize returns the largest size that fits and counts lines', () => {
  const fit = fitTextSize({
    texts: ['word '.repeat(10).trim()],
    width: 1_000,
    maxSize: 100,
    minSize: 20,
    maxLines: 1,
  });
  assert.ok(fit.fontSize < 100 && fit.fontSize > 20);
  assert.equal(fit.lines, 1);
  assert.equal(estimateWrappedLines('a\nb\nc', 40, 1_000), 3);
  assert.equal(estimateWrappedLines('', 40, 1_000), 1);
});

// Captions

test('caption fitting: short text keeps 56, long text shrinks toward 34 without clipping', () => {
  for (const canvas of [canvas1080, canvas720]) {
    assert.equal(
      fitRecordedCaption('Pair once with the code.', canvas).fontSize,
      56,
    );
    const medium = fitRecordedCaption(
      'w'.repeat(30) + ' ' + 'word '.repeat(18).trim(),
      canvas,
    );
    assert.ok(
      medium.fontSize < 56 && medium.fontSize >= 34,
      String(medium.fontSize),
    );
    assert.ok(medium.lines <= 2);
    const longest = fitRecordedCaption('word '.repeat(40).trim(), canvas);
    assert.equal(longest.fontSize, 34);
    assert.ok(longest.lines <= 3);
  }
});

function captionScene() {
  return {
    layout: 'device' as const,
    primary: { source: 'one', startFrame: 0, playbackRate: 1 },
  };
}

test('the caption band fits two 56 px lines and three 34 px lines at 1080p and 720p', () => {
  for (const canvas of [canvas1080, canvas720]) {
    const scale = getRecordedScale(canvas.height);
    const layout = getRecordedClipLayout({
      canvas,
      scene: captionScene(),
      sources: [{ id: 'one', width: 1920, height: 1080 }],
    });
    const padding = 2 * recordedCaptionPanel.paddingY * scale;
    const twoLines = 2 * 56 * recordedCaptionPanel.lineHeight * scale + padding;
    const threeSmall =
      3 * 34 * recordedCaptionPanel.lineHeight * scale + padding;
    assert.ok(layout.captionBand.height >= Math.ceil(twoLines) - 1);
    assert.ok(layout.captionBand.height >= Math.ceil(threeSmall));
    assert.ok(layout.captionBand.width > 0.85 * canvas.width);
  }
});

test('video rects stay inside the canvas and clear of the caption band with the taller band', () => {
  for (const canvas of [canvas1080, canvas720]) {
    for (const layoutName of ['device', 'split'] as const) {
      const layout = getRecordedClipLayout({
        canvas,
        scene: {
          layout: layoutName,
          heading: 'Heading',
          primary: { source: 'one', startFrame: 0, playbackRate: 1 },
          ...(layoutName === 'split'
            ? { secondary: { source: 'two', startFrame: 0, playbackRate: 1 } }
            : {}),
        },
        sources: [
          { id: 'one', width: 640, height: 360, label: 'One' },
          { id: 'two', width: 480, height: 480, label: 'Two' },
        ],
      });
      const canvasRect: Rect = { x: 0, y: 0, ...canvas };
      for (const video of [layout.primary, layout.secondary]) {
        if (!video) continue;
        assert.ok(rectInside(video, canvasRect));
        assert.ok(video.y + video.height <= layout.captionBand.y);
        assert.ok(video.width > 0 && video.height > 0);
      }
    }
  }
});

// Hard swaps

function cue(
  id: string,
  scene: string,
  startMs: number,
  endMs: number,
): RecordedCaptionCue {
  return { id, scene, startMs, endMs, text: id };
}

test('hard swaps: a 399 ms gap is closed and a 1,000 ms gap is kept', () => {
  const closed = closeShortCaptionGaps([
    cue('a', 's', 0, 1_000),
    cue('b', 's', 1_399, 2_000),
    cue('c', 's', 3_000, 4_000),
  ]);
  assert.equal(closed.closed, 1);
  assert.deepEqual(
    closed.cues.map((entry) => [entry.id, entry.startMs, entry.endMs]),
    [
      ['a', 0, 1_399],
      ['b', 1_399, 2_000],
      ['c', 3_000, 4_000],
    ],
  );
});

test('hard swaps: 999 ms closes, 1,000 ms stays, touching cues are unchanged', () => {
  assert.equal(
    closeShortCaptionGaps([cue('a', 's', 0, 500), cue('b', 's', 1_499, 2_000)])
      .closed,
    1,
  );
  const kept = closeShortCaptionGaps([
    cue('a', 's', 0, 500),
    cue('b', 's', 1_500, 2_000),
  ]);
  assert.equal(kept.closed, 0);
  assert.equal(kept.cues[0]?.endMs, 500);
  const touching = closeShortCaptionGaps([
    cue('a', 's', 0, 500),
    cue('b', 's', 500, 2_000),
  ]);
  assert.equal(touching.closed, 0);
});

test('hard swaps: cues of different scenes are untouched and the input is not mutated', () => {
  const input = [cue('a', 'one', 0, 500), cue('b', 'two', 700, 2_000)];
  const result = closeShortCaptionGaps(input);
  assert.equal(result.closed, 0);
  assert.equal(result.cues[0]?.endMs, 500);
  const gap = [cue('a', 's', 0, 500), cue('b', 's', 700, 900)];
  closeShortCaptionGaps(gap);
  assert.equal(gap[0]?.endMs, 500);
});

test('the smoke manifest closes its 400 ms caption gap on the output clock', () => {
  const { captions } = sampleManifest();
  const first = captions.find((entry) => entry.id === 'framed-note');
  const second = captions.find((entry) => entry.id === 'framed-follow-up');
  assert.ok(first && second);
  assert.equal(first.endMs, second.startMs);
});
