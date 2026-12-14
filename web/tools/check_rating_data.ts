/**
 * Does `ratingData.ts` really run outside React?
 *
 * The claim is that the data half of the history page is testable on its
 * own. If that is true, changing the segment rule is a five-second edit
 * plus one command -- no dev server, no browser. If it is not, every future
 * change means clicking through a page, and the "you can iterate on this
 * yourself" promise is empty.
 *
 * Node 22.18+ strips the types itself, so no extra dependency is needed:
 *
 *     cd web && node tools/check_rating_data.ts
 */
import { buildSeries, splitRuns, niceScale } from '../src/problems/versus/ratingData.ts';
import type { HistoryItem } from '../src/problems/versus/ratingData.ts';

function game(id: number, at: string, result: string,
              before: number | null, after: number | null,
              submissionId: number): HistoryItem {
    return {
        type: 'game', at, recordId: id, result: result as never,
        ratingBefore: before, ratingAfter: after, submissionId,
    };
}

function submit(id: number, at: string, submissionId: number): HistoryItem {
    return {
        type: 'submit', at, submissionId, codeHash: 'x', sizeBytes: 1,
        language: 'cpp',
    };
}

let failures = 0;

function check(label: string, actual: unknown, expected: unknown) {
    const ok = JSON.stringify(actual) === JSON.stringify(expected);
    if (!ok) {
        failures += 1;
        console.log(`  FAIL ${label}\n       got      ${JSON.stringify(actual)}` +
                    `\n       expected ${JSON.stringify(expected)}`);
    } else {
        console.log(`  ok   ${label}`);
    }
}

console.log('=== one segment, three games ===');
{
    const items: HistoryItem[] = [
        submit(1, '2026-01-01T00:00:00Z', 10),
        game(1, '2026-01-01T00:01:00Z', 'win', 1500, 1516, 10),
        game(2, '2026-01-01T00:02:00Z', 'loss', 1516, 1500, 10),
        game(3, '2026-01-01T00:03:00Z', 'win', 1500, 1516, 10),
    ];
    const series = buildSeries(items);
    check('one segment', series.segments.length, 1);
    check('three points', series.points.length, 3);
    check('ratings', series.points.map(p => p.value), [1516, 1500, 1516]);
    check('wins and losses counted', [series.segments[0].wins, series.segments[0].losses], [2, 1]);
}

console.log('=== a submit starts a new segment ===');
{
    const items: HistoryItem[] = [
        submit(1, '2026-01-01T00:00:00Z', 10),
        game(1, '2026-01-01T00:01:00Z', 'win', 1500, 1516, 10),
        submit(2, '2026-01-01T00:02:00Z', 11),
        game(2, '2026-01-01T00:03:00Z', 'win', 1516, 1532, 11),
    ];
    const series = buildSeries(items);
    check('two segments', series.segments.length, 2);
    check('second segment carries submission 11',
          series.segments[1].submissionId, 11);
}

console.log('=== a submit with no games still gets a row ===');
{
    const items: HistoryItem[] = [
        submit(1, '2026-01-01T00:00:00Z', 10),
        submit(2, '2026-01-01T00:01:00Z', 11),
        game(1, '2026-01-01T00:02:00Z', 'win', 1500, 1516, 11),
    ];
    const series = buildSeries(items);
    check('two segments', series.segments.length, 2);
    check('the empty one counts zero games', series.segments[0].games, 0);
}

console.log('=== violation and no_contest are voided, not losses ===');
{
    const items: HistoryItem[] = [
        submit(1, '2026-01-01T00:00:00Z', 10),
        game(1, '2026-01-01T00:01:00Z', 'win', 1500, 1516, 10),
        game(2, '2026-01-01T00:02:00Z', 'violation', null, null, 10),
        game(3, '2026-01-01T00:03:00Z', 'no_contest', null, null, 10),
    ];
    const series = buildSeries(items);
    const seg = series.segments[0];
    check('three games total', seg.games, 3);
    check('one win, zero losses', [seg.wins, seg.losses], [1, 0]);
    check('two voided', seg.voided, 2);
}

console.log('=== a missing rating breaks the line, not the point ===');
{
    // A violation has no rating change (L24: it is not settled), so there is
    // no point for it. The line must be broken across the gap rather than
    // drawn straight through -- a straight line would assert a rating path
    // that was never computed.
    const items: HistoryItem[] = [
        submit(1, '2026-01-01T00:00:00Z', 10),
        game(1, '2026-01-01T00:01:00Z', 'win', 1500, 1516, 10),
        game(2, '2026-01-01T00:02:00Z', 'violation', null, null, 10),
        game(3, '2026-01-01T00:03:00Z', 'win', 1516, 1532, 10),
    ];
    const series = buildSeries(items);
    check('two points (the violation is skipped)', series.points.length, 2);
    check('the series records one skipped game', series.skipped, 1);
    const runs = splitRuns(series.points);
    check('the line is broken into two runs', runs.length, 2);
}

console.log('=== game numbers stay real across a skip ===');
{
    const items: HistoryItem[] = [
        submit(1, '2026-01-01T00:00:00Z', 10),
        game(1, '2026-01-01T00:01:00Z', 'win', 1500, 1516, 10),
        game(2, '2026-01-01T00:02:00Z', 'violation', null, null, 10),
        game(3, '2026-01-01T00:03:00Z', 'win', 1516, 1532, 10),
    ];
    const series = buildSeries(items);
    check('points are games 1 and 3, not 1 and 2',
          series.points.map(p => p.game), [1, 3]);
}

console.log('=== niceScale keeps small wiggles readable ===');
{
    const scale = niceScale([1500, 1502, 1501], { minSpan: 100 });
    check('span is at least 100', scale !== null && scale.max - scale.min >= 100, true);
    check('empty values give no scale', niceScale([]), null);
}

console.log('=== empty history ===');
{
    const series = buildSeries([]);
    check('no points', series.points.length, 0);
    check('no segments', series.segments.length, 0);
}

console.log();
if (failures > 0) {
    console.log(`${failures} check(s) failed`);
    process.exit(1);
}
console.log('all checks passed -- ratingData.ts runs without React');