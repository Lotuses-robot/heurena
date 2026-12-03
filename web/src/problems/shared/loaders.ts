import { redirect, RouterContextProvider, type Params,  } from "react-router";
import { api } from '../../api/client.js';
import { authContext } from '../../api/session.js';

export async function loadProblemList({ context }: { context: RouterContextProvider }) {
    const json = await api.problems().then(e => e.json());
    return { ...json, ...context.get(authContext) };
}

/**
 * The problem page, for one track: `/problem/gomoku/ai`.
 *
 * **The track is a path segment.** It used to be a number in component state
 * with a "🔁" button that cycled through the list, so the address bar never
 * said which track you were looking at: a link could not be shared, a reload
 * landed on the first track, and the back button did nothing. A track selects
 * a whole dataset (ladder, games, your submission), so it is a place.
 *
 * An unknown track falls back to the first one rather than 404-ing -- a typo
 * in a hand-typed URL should land somewhere useful.
 *
 * **An unknown problem goes to the list.** `GET /api/problem/{id}` answers
 * `{"error": ...}` for an id nobody has, and every page below assumes a
 * `problem` with `tracks`; without this check the versus page dies on
 * `tracks.findIndex` and the engineering page on `tracks.find`. A hand-typed
 * or stale id is the same class of mistake as a typo in the track, so it gets
 * the same answer: somewhere useful, not a stack trace.
 */
export async function loadProblem({ params, context }: { params: Params, context: RouterContextProvider }) {
    const { id, track } = params;
    const res = await api.problems_id(id ?? '');
    if (!res.ok) return redirect('/problem');
    const problem = await res.json();
    if (!problem?.id) return redirect('/problem');
    const tracks: { id: string }[] = problem?.tracks ?? [];
    if (tracks.length > 0 && !tracks.some(t => t.id === track)) {
        return redirect(`/problem/${id}/${tracks[0].id}`);
    }
    const files = context.get(authContext).user ? await api.problems_id_resources(id ?? '').then(e => e.json()) : {};

    return { problem: problem, track: track ?? '', ...context.get(authContext), ...files };
}

/**
 * `/problem/gomoku` with no track -- send it to the first one.
 *
 * The address existed before tracks were in the URL, so somebody may have it
 * bookmarked or pasted in a chat. A 404 on a link that used to work is a
 * worse outcome than one extra round trip.
 *
 * Same guard as `loadProblem`: an id that does not resolve means the list,
 * because `problem.tracks[0]` on an error body is a crash, not a redirect.
 */
export async function loadProblemRedirect({ params }: { params: Params }) {
    const { id } = params;
    const res = await api.problems_id(id ?? '');
    if (!res.ok) return redirect('/problem');
    const problem = await res.json();
    if (!problem?.id) return redirect('/problem');
    const first = problem?.tracks?.[0]?.id;
    return redirect(first ? `/problem/${id}/${first}` : '/problem');
}
