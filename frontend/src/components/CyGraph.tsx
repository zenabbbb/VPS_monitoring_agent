import { useEffect, useRef, useState } from 'react';
import cytoscape from 'cytoscape';
import type { GraphEdge, GraphNode } from '../api';

export const TYPE_COLORS = ['host', 'process', 'service', 'job'] as const;

function cssVar(name: string): string {
  return getComputedStyle(document.documentElement).getPropertyValue(name).trim();
}

function useColorScheme(): string {
  const [scheme, setScheme] = useState(() =>
    window.matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light',
  );
  useEffect(() => {
    const mq = window.matchMedia('(prefers-color-scheme: dark)');
    const on = () => setScheme(mq.matches ? 'dark' : 'light');
    mq.addEventListener('change', on);
    return () => mq.removeEventListener('change', on);
  }, []);
  return scheme;
}

export default function CyGraph({
  nodes,
  edges,
  selected,
  onSelect,
}: {
  nodes: GraphNode[];
  edges: GraphEdge[];
  selected?: string | null;
  onSelect: (id: string) => void;
}) {
  const ref = useRef<HTMLDivElement>(null);
  const cyRef = useRef<cytoscape.Core | null>(null);
  const onSelectRef = useRef(onSelect);
  onSelectRef.current = onSelect;
  const scheme = useColorScheme();

  useEffect(() => {
    if (!ref.current) return;
    const ids = new Set(nodes.map((n) => n.id));
    const elements: cytoscape.ElementDefinition[] = [
      ...nodes.map((n) => ({
        data: { id: n.id, label: n.name || n.id },
        classes: [n.type, n.flagged ? 'flagged' : '', n.incomplete ? 'incomplete' : ''].filter(Boolean).join(' '),
      })),
      ...edges
        .filter((e) => ids.has(e.src) && ids.has(e.dst))
        .map((e) => ({ data: { id: `e${e.id}`, source: e.src, target: e.dst, label: e.type } })),
    ];

    const fg = cssVar('--text');
    const muted = cssVar('--text-muted');
    const line = cssVar('--border-strong');
    const bg = cssVar('--bg');
    const style: cytoscape.StylesheetJson = [
      {
        selector: 'node',
        style: {
          'background-color': cssVar('--c-other'),
          label: 'data(label)',
          color: fg,
          'font-size': 11,
          'text-valign': 'bottom',
          'text-margin-y': 4,
          'text-outline-color': bg,
          'text-outline-width': 2,
          width: 26,
          height: 26,
        },
      },
      ...TYPE_COLORS.map((t) => ({
        selector: `node.${t}`,
        style: { 'background-color': cssVar(`--c-${t}`) },
      })),
      { selector: 'node.host', style: { shape: 'round-rectangle', width: 34, height: 26 } },
      { selector: 'node.job', style: { shape: 'diamond' } },
      { selector: 'node.process', style: { shape: 'ellipse', width: 20, height: 20 } },
      { selector: 'node.incomplete', style: { 'border-width': 2, 'border-style': 'dashed', 'border-color': cssVar('--warn') } },
      { selector: 'node.flagged', style: { 'border-width': 3, 'border-style': 'solid', 'border-color': cssVar('--bad') } },
      {
        selector: 'node:selected',
        style: { 'overlay-color': cssVar('--accent'), 'overlay-opacity': 0.25, 'overlay-padding': 6 },
      },
      {
        selector: 'edge',
        style: {
          width: 1.5,
          'line-color': line,
          'target-arrow-color': line,
          'target-arrow-shape': 'triangle',
          'curve-style': 'bezier',
          label: 'data(label)',
          'font-size': 9,
          color: muted,
          'text-rotation': 'autorotate',
          'text-outline-color': bg,
          'text-outline-width': 2,
        },
      },
    ];

    const cy = cytoscape({
      container: ref.current,
      elements,
      style,
      layout: { name: 'cose', animate: false, nodeDimensionsIncludeLabels: true, padding: 20 } as cytoscape.LayoutOptions,
      minZoom: 0.1,
      maxZoom: 3,
    });
    // With few nodes, fit() zooms in a lot; keep labels at a sane size.
    if (cy.zoom() > 1.3) {
      cy.zoom(1.3);
      cy.center();
    }
    cy.on('tap', 'node', (evt) => onSelectRef.current(evt.target.id()));
    cyRef.current = cy;
    return () => {
      cy.destroy();
      cyRef.current = null;
    };
  }, [nodes, edges, scheme]);

  useEffect(() => {
    const cy = cyRef.current;
    if (!cy) return;
    cy.$(':selected').unselect();
    if (selected) cy.getElementById(selected).select();
  }, [selected, nodes, edges, scheme]);

  return (
    <div className="cy-wrap">
      <div ref={ref} className="cy" />
      <div className="cy-tools">
        <button type="button" className="btn btn-small" onClick={() => {
            const cy = cyRef.current;
            if (!cy) return;
            cy.fit(undefined, 20);
            if (cy.zoom() > 1.3) {
              cy.zoom(1.3);
              cy.center();
            }
          }}>
          Fit
        </button>
      </div>
    </div>
  );
}
