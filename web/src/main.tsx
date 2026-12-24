import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import { App } from './App'
import { BuildCheck, buildOf } from './net/buildCheck'
import { ConnectionStore } from './net/connection'
import { watchNotchSide } from './shell/notch'
import './style.css'

const root = document.getElementById('root')
if (!root) throw new Error('#root is missing from index.html')
// which side a phone's notch is on, for the insets of shell.css (FS-78)
watchNotchSide()
const store = new ConnectionStore()
// the build this page runs, read before anything else adds a script or a stylesheet; null under `npm run dev`
const build = new BuildCheck(buildOf(document))
build.follow(store)
store.start()
createRoot(root).render(
  <StrictMode>
    <App store={store} build={build} />
  </StrictMode>,
)
