/// <reference types="vite/client" />
declare module 'elkjs/lib/elk-worker.min.js?worker' {
  const W: { new (): Worker }
  export default W
}
