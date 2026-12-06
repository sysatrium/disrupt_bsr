import '@fontsource-variable/manrope';
import '@fontsource-variable/golos-text';
import './styles.css';
import { createRoot } from 'react-dom/client';
import { App } from './workspace';
import { SharedMinutes } from './minutes-delivery';

const shared = window.location.pathname.replace(/\/$/, '') === '/shared-minutes';
createRoot(document.getElementById('root')!).render(shared ? <SharedMinutes /> : <App />);
