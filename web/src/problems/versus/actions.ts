import { type Params } from "react-router";
import { api } from "../../api/client";

/**
 * 题目页表单的统一入口。两种 `type`：
 *
 * - `submit`：提交代码，可带一个 `model.bin`。
 * - `match` ：开始匹配。
 *
 * **为什么提交走 multipart 而不是 JSON**：表单里有一个文件输入，而
 * `application/x-www-form-urlencoded` 会把 `File` 丢掉（浏览器只提交文件名）。
 * 所以 `<Form>` 上写了 `encType="multipart/form-data"`，这里读到的
 * `formData.get('model')` 才是真正的文件对象。
 *
 * 文件大小不在这个函数里检查——浏览器端检查放在表单组件里，因为那需要在
 * 用户**选文件的瞬间**就给反馈。服务端仍然会再查一遍。
 *
 * **失败也要有回执。** 服务端的错误是这个形状：
 *
 *     {"error": {"code": "upload_budget_exhausted", "message": "..."}}
 *
 * 原版直接把 `e.json()` 丢回去，于是提交失败时表单上没有任何提示。
 * 这里统一成 `{error: {message}}` 的形状，让表单只有一条渲染路径。
 */
export async function actionProblem({ params, request }: { params: Params, request: Request }) {
    const formData = await request.formData();
    const type = formData.get('type');
    const code = formData.get('code');
    const track = formData.get('track');
    const language = formData.get('language');
    const model = formData.get('model');

    if (!params.id || !track || typeof track !== 'string') return null;
    if (type === 'submit' && typeof code === 'string') {
        // 没选文件时浏览器仍会提交一个 name 为空的 0 字节 File。
        // 把它当成「没带模型」，而不是「传了个空文件」——虽然服务端两种解释
        // 结果一样（0 字节归一成沿用），但在这里说清楚，读代码的人不用翻服务端。
        const file = model instanceof File && model.size > 0 ? model : null;
        const res = await api.problems_id_tracks_id_submission_put_multipart(
            params.id, track, code, typeof language === 'string' ? language : 'python', file,
        );
        const json = await res.json().catch(() => null);
        if (!res.ok) {
            // `code` 是给程序看的稳定标识，`message` 是给人看的。界面上只放
            // 后者，前者留在 console 里，排查时不用再去翻网络面板。
            const error = json?.error ?? {};
            console.warn('submit failed', res.status, error.code);
            // `track` 一起带回：配额是**按赛道**算的，页面必须知道这条回执
            // 属于哪条赛道，否则切了赛道还显示上一条赛道的配额（清单 §2.3）。
            return {
                type: 'submit',
                track,
                data: {
                    error: {
                        code: error.code ?? 'http_error',
                        message: error.message ?? `提交失败（HTTP ${res.status}）`,
                    },
                },
            };
        }
        return { type: 'submit', track, data: json };
    }
    else if (type === 'match') return { type: 'match', data: await api.problems_id_tracks_id_match_post(params.id, track).then(e => e.json()) };
    return null;
}