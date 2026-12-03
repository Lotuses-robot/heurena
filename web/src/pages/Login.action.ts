import { redirect } from 'react-router';
import { api } from '../api/client.js';
import { validateAccount } from '../lib/validate.js';

export async function actionLogin({ request }: { request: Request }) {
    const formData = await request.formData();

    const name = formData.get('name');
    const pwd = formData.get('pwd');

    if (typeof name !== 'string' || typeof pwd !== 'string') return 'Name or Pwd is empty.';
    const v = validateAccount(name, pwd);
    if (v.length > 0) return v;

    const res = await api.auth_login({ username: name, password: pwd }).then(e => e.json());
    if (res.user) return redirect('/');
    else return 'Username or password is not correct.';
}
