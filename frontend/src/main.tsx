import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import './design/base.css';
import { initTheme } from './design/theme.ts';
import { installFocusGuard } from './lib/focusGuard.ts';
import { createApiClient } from './api/client.ts';
import { App } from './app/App.tsx';
import { ApiProvider, LiveStoreProvider } from './live/hooks.ts';
import { createLiveStore } from './live/store.ts';

initTheme();
installFocusGuard();

const api = createApiClient();
const store = createLiveStore(api);

const root = document.getElementById('root');
if (root === null) throw new Error('index.html has no #root element');
createRoot(root).render(
  <StrictMode>
    <ApiProvider api={api}>
      <LiveStoreProvider store={store}>
        <App />
      </LiveStoreProvider>
    </ApiProvider>
  </StrictMode>,
);
// The store is plain TypeScript and created once; starting it here (not in an effect) keeps
// React's StrictMode double-mounting from opening the sockets twice.
store.start();
