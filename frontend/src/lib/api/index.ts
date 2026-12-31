import { useSession } from "../session";
import { createClient } from "./client";

export const api = createClient({ getToken: () => useSession.getState().token });
export { ApiError, NetworkError } from "./client";
export type * from "./types";
