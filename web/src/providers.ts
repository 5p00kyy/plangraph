/** Which model providers a screen may offer. Hermes's catalogue lists every provider it knows (about fifty), keyed or
 *  not; only the hosted-provider form shows all of them, so a key can be given. Everything else shows what can run. */
export interface Provider {
  id: string; name: string; models: string[]; ready: boolean; local: boolean; url: string; source: string; user: boolean
  /** How a key can be given here, decided by the server from Hermes's catalogue row: 'gateway' (Hermes takes it), 'server' (added at its
   *  own address), or '' (it cannot take a key here; `why` is Hermes's own reason when it signs in instead). */
  how?: 'gateway' | 'server' | ''
  why?: string
}
/** Whether the Hermes gateway answered; `fix` is the command that starts it. */
export interface GatewayState { up: boolean; say: string; fix: string }

/** Usable now: it has a key (or sign-in), or the user defined it themselves (a server they added). */
export const usable = (provs: Provider[]): Provider[] => provs.filter((p) => p.ready || p.user)

/** Usable and listing models: what a job's model picker may offer. */
export const pickable = (provs: Provider[]): Provider[] => usable(provs).filter((p) => p.models.length)

/** What the hosted form offers: every provider a key can be given to. Left out: servers on this network and servers the user
 *  defined (their own form), and providers that sign in or have no key slot (they would be a dead end after typing a key). */
export const hostedChoices = (provs: Provider[]): Provider[] => provs.filter((p) => !p.local && p.how !== '')

/** The providers the hosted form leaves out because they sign in instead of taking a key, with Hermes's reason. */
export const signInOnly = (provs: Provider[]): Provider[] => provs.filter((p) => !p.local && p.how === '' && !!p.why)

/** The hosted form's first choice: a provider with no key yet, since that is the one being added. */
export const defaultHosted = (provs: Provider[]): string => (provs.find((p) => !p.ready) ?? provs[0])?.id ?? ''

/** The hosted form needs the gateway (it reads the catalogue there and saves the key through it). */
export const hostedBlocked = (gw: GatewayState | null | undefined): GatewayState | null => (gw && !gw.up ? gw : null)
