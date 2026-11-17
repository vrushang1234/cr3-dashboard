import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import '../design/base.css';
import { initTheme } from '../design/theme.ts';
import { Gallery } from './Gallery.tsx';

initTheme();

const root = document.getElementById('root');
if (root === null) throw new Error('gallery.html has no #root element');
createRoot(root).render(
  <StrictMode>
    <Gallery />
  </StrictMode>,
);
