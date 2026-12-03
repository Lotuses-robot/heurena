import { redirect } from 'react-router';
import { api } from '../api/client.js';
import { validateAccount } from '../lib/validate.js';

export async function actionRegister({ request }: { request: Request }) {
    const formData = await request.formData();

    const name = formData.get('name');
    const pwd = formData.get('pwd');
    const inviteCode = formData.get('inviteCode')

    if (typeof name !== 'string' || typeof pwd !== 'string' || typeof inviteCode !== 'string') return 'Name or Pwd or InviteCode is empty.';
    const v = validateAccount(name, pwd);
    if (v.length > 0) return v;

    const res = await api.auth_register({ username: name, password: pwd, inviteCode: inviteCode }).then(e => e.json());
    if (res.user) return redirect('/');
    else return 'The invite code is wrong.';
}
