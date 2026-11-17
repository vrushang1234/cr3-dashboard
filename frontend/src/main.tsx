import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import './design/base.css';
import { initTheme } from './design/theme.ts';
import { App } from './App.tsx';

initTheme();

const root = document.getElementById('root');
if (root === null) throw new Error('index.html has no #root element');
createRoot(root).render(
  <StrictMode>
    <App />
  </StrictMode>,
);
