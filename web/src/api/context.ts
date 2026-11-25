import { createContext, redirect, RouterContextProvider, type Params,  } from "react-router";
import { api } from './client.js';

export type User = {
    user: null | {
        id: number,
        username: string,
        isAdmin: boolean
    }
};
export const authContext = createContext<User>({ user: null });
export async function authMiddleware({ context }: { context: Readonly<RouterContextProvider> }) {
    const me = await api.auth_me().then(e => e.json());
    context.set(authContext, me);
}

export async function loadAuthContext({ context }: { context: RouterContextProvider }) {
    return context.get(authContext);
}

export async function loadLoginRedirect({ context }: { context: RouterContextProvider }) {
    if (context.get(authContext).user) return redirect('/');
    return context.get(authContext);
}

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
 */
export async function loadProblem({ params, context }: { params: Params, context: RouterContextProvider }) {
    const { id, track } = params;
    const problem = await api.problems_id(id ?? '').then(e => e.json());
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
 */
export async function loadProblemRedirect({ params }: { params: Params }) {
    const { id } = params;
    const problem = await api.problems_id(id ?? '').then(e => e.json());
    const first = problem?.tracks?.[0]?.id;
    return redirect(first ? `/problem/${id}/${first}` : '/problem');
}

export async function loadRecord({ params, context }: { params: Params, context: RouterContextProvider }) {
    if (!context.get(authContext).user) return redirect('/NotLoginError');
    const { id, rid } = params;
    if (!id || !rid) return redirect('/');
    const record = await api.problems_id_record_rid(id, rid).then(e=>e.json());
    const problem = await api.problems_id(id).then(e=>e.json());
    const render = await api.problems_id_viewjs(id).catch(() => null);
    return { record: record, problem: problem, ...context.get(authContext), render: render };
}

export async function loadSubmission({ params, context }: { params: Params, context: RouterContextProvider }) {
    if (!context.get(authContext).user) return redirect('/NotLoginError');
    const { id, sid } = params;
    if (!id || !sid) return { ...context.get(authContext) };
    // The problem comes along so the page can show its title instead of the
    // slug, and link back to it.
    const problem = await api.problems_id(id).then(e => e.json());
    return {
        ...context.get(authContext),
        problem,
        submission: { ...(await api.problems_id_submission_sid(id, sid).then(e => e.json())) },
        sid: sid,
        id: id,
    };
}

/**
 * One player's history on one track:
 * `/problem/gomoku/ai/history?user=alice`.
 *
 * **The track is a path segment, the person is a query parameter.** That is
 * the same split the rest of the app uses: the path names the place (this
 * problem, this track), the query selects within it. It also keeps `history`
 * a static segment *after* `:track`, so a track called "history" would still
 * route correctly.
 *
 * A missing `user` means "whoever is looking", which the page fills in.
 *
 * **No auth redirect.** The history endpoint requires a session and the page
 * says so in place; bouncing to a login page would lose the name in the URL,
 * which is the only reason the address is this specific.
 */
export async function loadHistory({ params, request, context }: {
    params: Params, request: Request, context: RouterContextProvider,
}) {
    const { id, track } = params;
    if (!id || !track) return redirect('/');
    const problem = await api.problems_id(id).then(e => e.json());
    const tracks: { id: string }[] = problem?.tracks ?? [];
    if (tracks.length > 0 && !tracks.some(t => t.id === track)) {
        return redirect(`/problem/${id}/${tracks[0].id}/history`);
    }
    return {
        ...context.get(authContext),
        problem,
        track,
        // **`watched`, not `user`.** `authContext` already puts a `user` key in
        // the loader data (the logged-in account), and spreading it first means
        // a second `user` would silently overwrite it -- the page would then
        // read the watched name as "who am I" and the no-session branch would
        // never fire. One key, one meaning.
        watched: new URL(request.url).searchParams.get('user') ?? '',
    };
}