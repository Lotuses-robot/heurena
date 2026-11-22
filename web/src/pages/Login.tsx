import { Form, Link, useActionData } from 'react-router';

export default function Login() {
    const tryLogin = useActionData();
    return (
        <div className='container'>
            <h2 className='center'> 登录你的账号 · Heurena </h2>
            <Form method='post' action='/login' className='container login-container'>
                <label><input name='name' type='text' required placeholder='Username...'/></label>
                <label><input name='pwd' type='password' required placeholder='Password...'/></label>
                <b>{ tryLogin ? (<p className='error-text'>{tryLogin}</p>) : (<></>)}</b>
                <div className='form-actions'>
                    <button>Login</button>
                    <Link to='/register'>Register</Link>
                </div>
            </Form>
        </div>
    );
}