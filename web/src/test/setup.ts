/**
 * Loaded before every unit test file (vite.config.ts `test.setupFiles`), card F44.
 *
 * Testing Library waits 1000 ms by default in `waitFor` and `findBy*`. On a loaded CI runner or a busy dev box a render
 * that takes 100 ms alone has taken over a second, and a test failed with nothing wrong in the code (desktopDialog and
 * deviceUpload each cost a CI gate that way). A longer limit costs nothing when the awaited thing arrives: the wait ends
 * as soon as it does. It only makes a genuinely missing element take 5 s to fail instead of 1 s.
 */
import { configure } from '@testing-library/react'

configure({ asyncUtilTimeout: 5000 })
