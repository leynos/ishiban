/** @file Compose live and deterministic in-memory board feeds at browser startup. */
import {createRoot} from 'react-dom/client';
import {liveFeed} from './client';
import {createDemoSnapshot} from './demo';
import {memoryFeed} from './memory-feed';
import {Application, initialBoardMode} from './ui/application';

const feeds = {live: liveFeed, demo: memoryFeed(createDemoSnapshot())};
const initialMode = initialBoardMode(globalThis.location.search);
const root = document.querySelector('#root');
if (root) createRoot(root).render(<Application feeds={feeds} initialMode={initialMode} />);
