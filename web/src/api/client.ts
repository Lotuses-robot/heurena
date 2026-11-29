const headers = { 'Content-Type': 'application/json' };

class API {
    async auth_me(): Promise<Response> {
        return await fetch('/api/auth/me');
    }
    async auth_logout(): Promise<void> {
        await fetch('/api/auth/logout', { method: 'POST' });
    }
    async auth_login( json: { username: string, password: string } ): Promise<Response> {
        return await fetch('/api/auth/login', {
            method: 'POST',
            headers: headers,
            body: JSON.stringify(json)
        });
    }
    async auth_register( json: { inviteCode: string, username: string, password: string } ): Promise<Response> {
        return await fetch('/api/auth/register', {
            method: 'POST',
            headers: headers,
            body: JSON.stringify(json)
        });
    }

    async problems(): Promise<Response> {
        return await fetch('/api/problem');
    }
    async problems_id(id: string): Promise<Response> {
        return await fetch(`/api/problem/${id}`);
    }
    async problems_id_resources(id: string): Promise<Response> {
        return await fetch(`/api/problem/${id}/resources`);
    }
    async problems_id_tracks_id_ladder(id: string, track: string): Promise<Response> {
        return await fetch(`/api/problem/${id}/tracks/${track}/ladder`);
    }
    /**
     * 永远实时重算的榜。赛道结束后 `/ladder` 换成冻结快照，这一条不会——
     * 「现在的 standings 会是什么样」（L47）。versus 用它填 Ladder 栏，
     * 让 Final 栏（冻结快照）和它各显示各的。
     */
    async problems_id_tracks_id_ladder_live(id: string, track: string): Promise<Response> {
        return await fetch(`/api/problem/${id}/tracks/${track}/ladder/live`);
    }
    async problems_id_tracks_id_games(id: string, track: string, page?: number, limit?: number, by?: string) {
        return await fetch(`/api/problem/${id}/tracks/${track}/games?page=${page ?? 1}&limit=${limit ?? 20}&${by ? `by=${by}` : ''}`);
    }
    async problems_id_tracks_id_history(id: string, track: string, by: string): Promise<Response> {
        return await fetch(`/api/problem/${id}/tracks/${track}/history?by=${encodeURIComponent(by)}`);
    }
    async problems_id_tracks_id_mysubmission(id: string, track: string) {
        return await fetch(`/api/problem/${id}/tracks/${track}/mysubmission`);
    }
    async problems_id_tracks_id_match(id: string, track: string) {
        return await fetch(`/api/problem/${id}/tracks/${track}/match`);
    }
    async problems_id_record_rid(id: string, rid: string) {
        return await fetch(`/api/problem/${id}/record/${rid}`);
    }
    async problems_id_viewjs(id: string) {
        return await import(/* @vite-ignore */ `/api/problem/${id}/view.js`);
    }
    async problems_id_submission_sid(id: string, sid: string) {
        return await fetch(`/api/problem/${id}/submission/${sid}`);
    }
    // ── 工程题独有的四个端点 ────────────────────────────────────────────
    // `mysubmission` / `ladder` 的路径和对战题一模一样，这里没有第二份方法：
    // 服务端按 `problems.kind` 分流（`engineering/routes.py` 顶部），前端
    // 复用上面那三个即可。下面四个是工程题才注册的路径。
    /** 我的提交历史（全部，新的在前）。工程题独有；对战题每人只有一行。 */
    async problems_id_tracks_id_submissions(id: string, track: string): Promise<Response> {
        return await fetch(`/api/problem/${id}/tracks/${track}/submissions`);
    }
    /**
     * 一份工程题提交的详情。**注意 track 段**：对战题的同名端点
     * `problems_id_submission_sid` 没有 track（记录 id 全局唯一），
     * 工程题的在 `tracks/{track}/` 下面，两份不能混用。
     */
    async problems_id_tracks_id_submission_sid(id: string, track: string, sid: string): Promise<Response> {
        return await fetch(`/api/problem/${id}/tracks/${track}/submission/${sid}`);
    }
    /** final 榜（系统测试后冻结）。和 `/ladder` 是两张榜，不是同一张的换个皮。 */
    async problems_id_tracks_id_ladder_final(id: string, track: string): Promise<Response> {
        return await fetch(`/api/problem/${id}/tracks/${track}/ladder/final`);
    }
    /** 系统测试进度：让客户端分得清「还在跑」和「跑完了，没变化」。 */
    async problems_id_tracks_id_systemtest(id: string, track: string): Promise<Response> {
        return await fetch(`/api/problem/${id}/tracks/${track}/systemtest`);
    }

    async problems_id_tracks_id_match_post(id: string, track: string): Promise<Response> {
        return await fetch(`/api/problem/${id}/tracks/${track}/match`, {
            method: 'POST',
            headers: headers,
            body: null
        });
    }
    async problems_id_tracks_id_submission_put(id: string, track: string, code: string, language: string): Promise<Response> {
        return await fetch(`/api/problem/${id}/tracks/${track}/mysubmission`, {
            method: 'PUT',
            headers: headers,
            body: JSON.stringify({ code: code, language: language })
        });
    }
    /**
     * 带模型的提交（multipart 版本）。
     *
     * **不能手写 `Content-Type`。** 浏览器给 `FormData` 自动加上
     * `multipart/form-data; boundary=...`；一旦手写这个头，boundary 就丢了，
     * 服务端解析直接失败（清单 §五）。
     *
     * `model` 不传表示「沿用上一次的模型」，不扣配额。这是服务端定下的语义
     * （`设计-model.bin数据结构与流程.md` §2.3），不是「这次没有模型」。
     */
    async problems_id_tracks_id_submission_put_multipart(
        id: string, track: string, code: string, language: string,
        model?: File | null,
    ): Promise<Response> {
        const form = new FormData();
        form.append('code', code);
        form.append('language', language);
        // 空文件也是一种「没带模型」：服务端把 0 字节归一成沿用。
        // 但仍然只在选了文件时才 append，语义更直白。
        if (model) form.append('model', model);
        return await fetch(`/api/problem/${id}/tracks/${track}/mysubmission`, {
            method: 'PUT',
            body: form,
        });
    }
}

export const api = new API();