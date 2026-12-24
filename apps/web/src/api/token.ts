/** The access token for a shared server, kept in this browser. A server that only answers to
 * this machine, or that sits behind a sign-in proxy, needs none. */
const KEY = "rs3wb.token";

export const accessToken = {
  get: () => localStorage.getItem(KEY),
  set: (token: string) => localStorage.setItem(KEY, token),
  clear: () => localStorage.removeItem(KEY),
};
