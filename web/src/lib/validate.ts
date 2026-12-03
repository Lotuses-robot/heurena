/**
 * 登录与注册共用的账号校验。
 *
 * 返回空字符串表示通过，否则返回给用户看的英文句子（这条是历史写法，
 * 风格约定 §四 记着它和「成句用中文」不一致；改它会同时改变两个表单的
 * 表现，所以留作单独一次改动）。
 */
export function validateAccount(name: string, pwd: string): string {
    if (!(/^[A-Za-z][A-Za-z0-9_]{0,31}$/.test(name))) return ('Name must be (^[A-Za-z][A-Za-z0-9_]{0,31}$).');
    if (pwd.length < 8) return ('Password should be not shorter than 8 chars.');
    return '';
}
