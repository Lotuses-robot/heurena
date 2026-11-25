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
    async problems_id_tracks_id_games(id: string, track: string, page?: number, limit?: number, by?: string) {
        return await fetch(`/api/problem/${id}/tracks/${track}/games?page=${page ?? 1}&limit=${limit ?? 20}&${by ? `by=${by}` : ''}`);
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
}

export const api = new API();