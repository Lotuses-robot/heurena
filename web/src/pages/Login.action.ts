import { redirect } from 'react-router';
import { api } from '../api/client.js';

function validater(name: string, pwd: string): string {
    if (!(/^[A-Za-z][A-Za-z0-9_]{0,31}$/.test(name))) return ('Name must be (^[A-Za-z][A-Za-z0-9_]{0,31}$).');
    if (pwd.length < 8) return ('Password should be not shorter than 8 chars.');
    return '';
}

export async function actionLogin({ request }: { request: Request }) {
    const formData = await request.formData();
    
    const name = formData.get('name');
    const pwd = formData.get('pwd');
    
    if (typeof name !== 'string' || typeof pwd !== 'string') return 'Name or Pwd is empty.';
    const v = validater(name, pwd);
    if (v.length > 0) return v;

    const res = await api.auth_login({ username: name, password: pwd }).then(e => e.json());
    if (res.user) return redirect('/');
    else return 'Username or password is not correct.';
}
