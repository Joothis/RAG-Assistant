import { httpApi, type Api } from "./client";
import { mockApi } from "./mock";

export const MOCK_MODE = import.meta.env.MODE === "mock" || import.meta.env.VITE_MOCK === "1";

export const api: Api = MOCK_MODE ? mockApi : httpApi;
export { ApiError } from "./client";
export type * from "./types";
