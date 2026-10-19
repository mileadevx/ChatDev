/**
 * Simple hash function for strings
 */
function getHash(str) {
    let hash = 0;
    for (let i = 0; i < str.length; i++) {
        hash = str.charCodeAt(i) + ((hash << 5) - hash);
        hash = hash | 0; // Convert to 32bit integer
    }
    return Math.abs(hash);
}

// Curated 3-stop node gradients drawn from the active theme's colour families
const PREDEFINED_PALETTES = [
    { gradient: 'linear-gradient(135deg, var(--accent), var(--info), var(--success))', shadow: 'rgb(var(--info-rgb) / 0.28)' },
    { gradient: 'linear-gradient(135deg, var(--success), var(--accent), var(--info))', shadow: 'rgb(var(--accent-rgb) / 0.28)' },
    { gradient: 'linear-gradient(135deg, var(--danger), var(--warning), var(--accent))', shadow: 'rgb(var(--warning-rgb) / 0.28)' },
    { gradient: 'linear-gradient(135deg, var(--warning), var(--success), var(--info))', shadow: 'rgb(var(--success-rgb) / 0.28)' },
    { gradient: 'linear-gradient(135deg, var(--highlight), var(--accent), var(--danger))', shadow: 'rgb(var(--highlight-rgb) / 0.28)' },
    { gradient: 'linear-gradient(135deg, var(--highlight), var(--danger), var(--warning))', shadow: 'rgb(var(--danger-rgb) / 0.28)' },
    { gradient: 'linear-gradient(135deg, var(--highlight), var(--info), var(--accent))', shadow: 'rgb(var(--info-rgb) / 0.28)' },
    { gradient: 'linear-gradient(135deg, var(--success), var(--info), var(--accent))', shadow: 'rgb(var(--info-rgb) / 0.28)' },
    { gradient: 'linear-gradient(135deg, var(--warning), var(--success), var(--accent))', shadow: 'rgb(var(--success-rgb) / 0.28)' },
    { gradient: 'linear-gradient(135deg, var(--warning), var(--danger), var(--highlight))', shadow: 'rgb(var(--warning-rgb) / 0.28)' },
    { gradient: 'linear-gradient(135deg, var(--accent), var(--highlight), var(--info))', shadow: 'rgb(var(--highlight-rgb) / 0.28)' },
    { gradient: 'linear-gradient(135deg, var(--accent), var(--info), var(--highlight))', shadow: 'rgb(var(--highlight-rgb) / 0.28)' },
    { gradient: 'linear-gradient(135deg, var(--warning), var(--warning), var(--danger))', shadow: 'rgb(var(--danger-rgb) / 0.28)' },
    { gradient: 'linear-gradient(135deg, var(--accent), var(--warning), var(--highlight))', shadow: 'rgb(var(--warning-rgb) / 0.28)' },
    { gradient: 'linear-gradient(135deg, var(--success), var(--accent), var(--info))', shadow: 'rgb(var(--accent-rgb) / 0.28)' },
];

// Cache for consistent mapping within a session to avoid collisions
const assignedColors = new Map();
const usedIndices = new Set();

/**
 * Generate stable dynamic styles for a node based on its type string.
 * This ensures new node types automatically get distinct, pleasant colors
 * by mapping them to a curated list of harmonious palettes.
 * 
 * @param {string} nodeType - The type of the node (e.g., 'agent', 'python', 'custom')
 * @returns {Object} CSS variable overrides for the node
 */
export function getNodeStyles(nodeType) {
    if (!nodeType) return {};

    // Return cached assignment if exists
    if (assignedColors.has(nodeType)) {
        const cachedIndex = assignedColors.get(nodeType);
        const cachedPalette = PREDEFINED_PALETTES[cachedIndex];
        return {
            '--node-gradient': cachedPalette.gradient,
            '--node-shadow-color': cachedPalette.shadow
        };
    }

    const hash = getHash(nodeType);
    const len = PREDEFINED_PALETTES.length;
    let index = hash % len + 1;

    // Open addressing: Linear probing to find the next available color slot
    // This helps avoid visual collisions for different node types in the same session
    for (let i = 0; i < len; i++) {
        const candidateIndex = (index + i) % len;
        if (!usedIndices.has(candidateIndex)) {
            index = candidateIndex;
            break;
        }
    }

    assignedColors.set(nodeType, index);
    usedIndices.add(index);

    const palette = PREDEFINED_PALETTES[index];
    return {
        '--node-gradient': palette.gradient,
        '--node-shadow-color': palette.shadow
    };
}
