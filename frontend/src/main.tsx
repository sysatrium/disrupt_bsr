import '@fontsource-variable/manrope';
import '@fontsource-variable/golos-text';
import './styles.css';
import { createRoot } from 'react-dom/client';
import { App } from './workspace';

createRoot(document.getElementById('root')!).render(<App />);
