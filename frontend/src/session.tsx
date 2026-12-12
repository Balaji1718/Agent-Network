import { createContext, useContext } from 'react';
import type { Profile, Session } from './api';
import { request } from './api';

export type Call = typeof request;
export interface SessionControls {
  session: Session | null; call: Call; connect: (id: string, token: string) => Promise<void>;
  prompt: () => void; disconnect: () => void; updateProfile: (profile: Profile) => void;
  replaceToken: (id: string, token: string) => void; notify: (message: string) => void;
}
export const SessionContext = createContext<SessionControls | null>(null);
export function useSession() {
  const value = useContext(SessionContext);
  if (!value) throw new Error('Missing agent session provider.');
  return value;
}
