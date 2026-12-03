/**
 * Does `ratingData.ts` really run outside React?
 *
 * The claim in the implementation doc is that the data half is testable on
 * its own. If that is true, changing the win-rate rule is a five-second edit
 * plus one command -- no dev server, no browser. If it is not, every future
 * change means clicking through a page, and the "you can iterate on this
 * yourself" promise is empty.
 *
 * Run with the project's own TypeScript runner so no new dependency is
 * needed:
 *
 *     cd web && npx tsx tools/check_rating_data.ts
 */
import { buildSeries, splitRuns, RECENT_GAMES } from '../src/components/ratingData.ts';
import type { HistoryItem } from '../src/api/types.ts';

function game(id: number, at: string, result: string,
              before: number | null, after: number | null,
              submissionId: number): HistoryItem {
    return {
        type: 'game', at, recordId: id, result: result as never,
        ratingBefore: before, ratingAfter: after, submissionId,
    } as HistoryItem;
}

function submit(id: number, at: string, submissionId: number): HistoryItem {
    return {
        type: 'submit', at, submissionId, codeHash: 'x', sizeBytes: 1,
        language: 'cpp',
    } as HistoryItem;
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

console.log('=== rating mode: one segment, three games ===');
{
    const items: HistoryItem[] = [
        submit(1, '2026-01-01T00:00:00Z', 10),
        game(1, '2026-01-01T00:01:00Z', 'win', 1500, 1516, 10),
        game(2, '2026-01-01T00:02:00Z', 'loss', 1516, 1500, 10),
        game(3, '2026-01-01T00:03:00Z', 'win', 1500, 1516, 10),
    ];
    const series = buildSeries(items, 'rating');
    check('one segment', series.segments.length, 1);
    check('three points', series.points.length, 3);
    check('ratings', series.points.map(p => p.value), [1516, 1500, 1516]);
}

console.log('=== a submit starts a new segment ===');
{
    const items: HistoryItem[] = [
        submit(1, '2026-01-01T00:00:00Z', 10),
        game(1, '2026-01-01T00:01:00Z', 'win', 1500, 1516, 10),
        submit(2, '2026-01-01T00:02:00Z', 11),
        game(2, '2026-01-01T00:03:00Z', 'win', 1516, 1532, 11),
    ];
    const series = buildSeries(items, 'rating');
    check('two segments', series.segments.length, 2);
    check('second segment carries submission 11',
          series.segments[1].submissionId, 11);
}

console.log('=== r15 denominator: violation and no_contest excluded ===');
{
    // Twelve wins, then one violation and one no_contest. If they counted,
    // the rate would be 12/14 = 86%; the platform rule says 12/12 = 100%.
    const items: HistoryItem[] = [submit(1, '2026-01-01T00:00:00Z', 10)];
    for (let i = 0; i < 12; i += 1) {
        items.push(game(i, `2026-01-01T00:${String(i).padStart(2, '0')}:00Z`,
                        'win', 1500 + i, 1516 + i, 10));
    }
    items.push(game(90, '2026-01-01T01:00:00Z', 'violation', null, null, 10));
    items.push(game(91, '2026-01-01T01:01:00Z', 'no_contest', null, null, 10));

    const series = buildSeries(items, 'r15');
    const last = series.points[series.points.length - 1];
    check('rate is 1.0 (12 of 12 effective), not 0.86', last.value, 1);
}

console.log('=== r15 uses at most RECENT_GAMES ===');
{
    const items: HistoryItem[] = [submit(1, '2026-01-01T00:00:00Z', 10)];
    // 20 games: 5 losses then 15 wins. The window should hold only the last
    // 15, all wins.
    for (let i = 0; i < 5; i += 1) {
        items.push(game(i, `2026-01-01T00:0${i}:00Z`, 'loss', 1500, 1490, 10));
    }
    for (let i = 0; i < 15; i += 1) {
        items.push(game(100 + i, `2026-01-01T01:${String(i).padStart(2, '0')}:00Z`,
                        'win', 1500, 1516, 10));
    }
    const series = buildSeries(items, 'r15');
    const last = series.points[series.points.length - 1];
    check(`window is ${RECENT_GAMES}`, last.windowSize, RECENT_GAMES);
    check('all 15 in the window were wins', last.windowWins, 15);
    check('rate is 1.0', last.value, 1);
}

console.log('=== fewer than RECENT_GAMES games divides by the real count ===');
{
    const items: HistoryItem[] = [
        submit(1, '2026-01-01T00:00:00Z', 10),
        game(1, '2026-01-01T00:01:00Z', 'win', 1500, 1516, 10),
        game(2, '2026-01-01T00:02:00Z', 'loss', 1516, 1500, 10),
    ];
    const series = buildSeries(items, 'r15');
    const last = series.points[series.points.length - 1];
    check('window size counts real games', last.windowSize, 2);
    check('one of two -> 0.5', last.value, 0.5);
}

console.log('=== a missing rating breaks the line, not the point ===');
{
    // A violation has no rating change (L24: it is not settled), so rating
    // mode has no point for it. The line must be broken across the gap
    // rather than drawn straight through -- a straight line would assert a
    // rating path that was never computed.
    const items: HistoryItem[] = [
        submit(1, '2026-01-01T00:00:00Z', 10),
        game(1, '2026-01-01T00:01:00Z', 'win', 1500, 1516, 10),
        game(2, '2026-01-01T00:02:00Z', 'violation', null, null, 10),
        game(3, '2026-01-01T00:03:00Z', 'win', 1516, 1532, 10),
    ];
    const series = buildSeries(items, 'rating');
    check('two points (the violation is skipped)', series.points.length, 2);
    check('the series records one skipped game', series.skipped, 1);
    const runs = splitRuns(series.points);
    check('the line is broken into two runs', runs.length, 2);
}

console.log('=== empty history ===');
{
    const series = buildSeries([], 'rating');
    check('no points', series.points.length, 0);
    check('no segments', series.segments.length, 0);
}

console.log();
if (failures > 0) {
    console.log(`${failures} check(s) failed`);
    process.exit(1);
}
console.log('all checks passed -- ratingData.ts runs without React');