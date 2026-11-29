import { redirect, RouterContextProvider, type Params } from "react-router";
import { api } from '../../api/client.js';
import { authContext } from '../../api/session.js';

/**
 * 一份工程题提交的详情：`/problem/heur/2026/submission/42`。
 *
 * 形状和 `loadSubmission` 一样，**登录是硬要求**（服务端对非作者只给公开
 * 字段，对未登录直接 401）。`track` 一起带回：详情请求要它，页头的返回
 * 链接也要它。
 *
 * 地址里的 `:track` 是 `'submission'` 这种情况不会发生——路由匹配的是
 * `:track/submission/:sid`（三段），静态段 `submission` 只可能出现在第三段
 * 位置（versus 的 `submission/:sid` 是两段），两者段数不同，不会打架。
 * 见 `router.tsx` 的注释。
 */
export async function loadEngineeringSubmission({ params, context }: { params: Params, context: RouterContextProvider }) {
    if (!context.get(authContext).user) return redirect('/NotLoginError');
    const { id, track, sid } = params;
    if (!id || !track || !sid) return { ...context.get(authContext) };
    const problem = await api.problems_id(id).then(e => e.json());
    return {
        ...context.get(authContext),
        problem,
        track,
        submission: await api.problems_id_tracks_id_submission_sid(id, track, sid).then(e => e.json()),
        sid,
        id,
    };
}
