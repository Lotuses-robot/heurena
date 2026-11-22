const headers = { 'Content-Type': 'application/json' };

class API {
    async auth_me(): Promise<any> {
        return await fetch('/api/auth/me').then(e => e.json());
    }
    async auth_logout(): Promise<void> {
        await fetch('/api/auth/logout', { method: 'POST' });
    }
    async auth_login( json: { username: string, password: string } ): Promise<any> {
        return await fetch('/api/auth/login', {
            method: 'POST',
            headers: headers,
            body: JSON.stringify(json)
        }).then(e => e.json());
    }
    async auth_register( json: { inviteCode: string, username: string, password: string } ): Promise<any> {
        return await fetch('/api/auth/register', {
            method: 'POST',
            headers: headers,
            body: JSON.stringify(json)
        }).then(e => e.json());
    }

    async problems(): Promise<any> {
        return await fetch('/api/problems').then(e => e.json());
    }
    async problems_id(id: string): Promise<any> {
        return await fetch(`/api/problems/${id}`).then(e => e.json());
    }
    async problems_id_resources(id: string): Promise<any> {
        return await fetch(`/api/problems/${id}/resources`).then(e => e.json());
    }
    async problems_id_ladder(id: string): Promise<any> {
        return await fetch(`/api/problems/${id}/ladder`).then(e => e.json());
    }

    async problems_id_match_post(id: string): Promise<any> {
        return await fetch(`/api/problems/${id}/match`, {
            method: 'POST',
            headers: headers,
            body: null
        }).then(e => e.json());
    }
    async problems_id_submission_put(id: string, code: string): Promise<any> {
        return await fetch(`/api/problems/${id}/submission`, {
            method: 'PUT',
            headers: headers,
            body: JSON.stringify({ code: code })
        }).then(e => e.json());
    }
}

export const api = new API();