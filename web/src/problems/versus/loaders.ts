import { redirect, RouterContextProvider, type Params } from "react-router";
import { api } from '../../api/client.js';
import { authContext } from '../../api/session.js';

/**
 * 这几个页面只有 versus 有。工程题手打进来（比如把 versus 的对局地址改成
 * 工程题 id）会读到对战题的表，得到 404 —— 回到题目页，那里会转到它自己的
 * 第一条赛道。
 *
 * 只查 kind，不查别的：`GET /api/problem/{id}` 对所有人字节相同，不需要会话。
 */
async function requireVersus(id: string): Promise<boolean> {
    const res = await api.problems_id(id);
    if (!res.ok) return false;
    const problem = await res.json();
    return problem?.kind === 'versus';
}

export async function loadRecord({ params, context }: { params: Params, context: RouterContextProvider }) {
    const { id, rid } = params;
    if (!id || !rid) return redirect('/');
    // Kind first: an engineering problem has no records, and sending an
    // anonymous visitor to the login page for a page that does not exist
    // would be a second wrong answer.
    if (!await requireVersus(id)) return redirect(`/problem/${id}`);
    if (!context.get(authContext).user) return redirect('/NotLoginError');
    const record = await api.problems_id_record_rid(id, rid).then(e=>e.json());
    const problem = await api.problems_id(id).then(e=>e.json());
    const render = await api.problems_id_viewjs(id).catch(() => null);
    return { record: record, problem: problem, ...context.get(authContext), render: render };
}

export async function loadSubmission({ params, context }: { params: Params, context: RouterContextProvider }) {
    const { id, sid } = params;
    if (!id || !sid) return { ...context.get(authContext) };
    if (!await requireVersus(id)) return redirect(`/problem/${id}`);
    if (!context.get(authContext).user) return redirect('/NotLoginError');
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
    if (!await requireVersus(id)) return redirect(`/problem/${id}`);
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
