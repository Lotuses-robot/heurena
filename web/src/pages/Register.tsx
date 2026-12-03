import { Form, useActionData } from 'react-router';

export default function Register() {
    const tryRegister = useActionData();
    return (
        <div className='container'>
            <h2 className='center'> 注册你的账号 · Heurena </h2>
            <Form method='post' action='/register' className='container login-container'>
                <label><input name='name' type='text' required placeholder='Username...'/></label>
                <label><input name='pwd' type='password' required placeholder='Password...'/></label>
                <label><input name='inviteCode' type='text' required placeholder='Invite Code...'/></label>
                <b className='error-text'>{ tryRegister ? (<p>{tryRegister}</p>) : (<></>)}</b>
                <div className='form-actions'>
                    <button>Register</button>
                </div>
            </Form>
        </div>
    );
}