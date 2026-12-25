function calculateLightPath(level, orientations) {
  const segments = [];
  const lit = {};

  // Initialize lit for crystals and lighthouses
  if (level.crystals) {
    level.crystals.forEach(crystal => {
      lit[`crystal-${crystal.row}-${crystal.col}`] = false;
    });
  }
  if (level.lighthouses) {
    level.lighthouses.forEach(lighthouse => {
      lit[`lighthouse-${lighthouse.row}-${lighthouse.col}`] = false;
    });
  }

  // Helper to get effective orientation
  function getEffectiveOrientation(row, col) {
    const piece = level.pieces.find(p => p.row === row && p.col === col);
    if (!piece) return null;
    return orientations[`${row}-${col}`] || piece.orientation;
  }

  // Reflection logic
  function reflect(direction, effectiveOrientation) {
    if (effectiveOrientation === '/') {
      switch (direction) {
        case 'right': return ['up', -1, 0];
        case 'left': return ['down', 1, 0];
        case 'up': return ['right', 0, 1];
        case 'down': return ['left', 0, -1];
      }
    } else if (effectiveOrientation === '\\') {
      switch (direction) {
        case 'right': return ['down', 1, 0];
        case 'left': return ['up', -1, 0];
        case 'up': return ['left', 0, -1];
        case 'down': return ['right', 0, 1];
      }
    }
    return [direction, 0, 0];
  }

  // Boundary check: level.size is [rows, cols]
  const maxRow = level.size[0];
  const maxCol = level.size[1];

  // Visited set for cycle detection: (row, col, direction)
  const visited = new Set();

  function traverse(row, col, direction) {
    // Check boundaries
    if (row < 1 || row > maxRow || col < 1 || col > maxCol) return;

    // Cycle detection
    const stateKey = `${row}-${col}-${direction}`;
    if (visited.has(stateKey)) return;
    visited.add(stateKey);

    // Record segment
    segments.push({ row, col, direction });

    // Check for crystal
    const crystal = level.crystals && level.crystals.find(c => c.row === row && c.col === col);
    if (crystal) {
      lit[`crystal-${row}-${col}`] = true;
      const nextRow = row + (direction === 'down' ? 1 : direction === 'up' ? -1 : 0);
      const nextCol = col + (direction === 'right' ? 1 : direction === 'left' ? -1 : 0);
      traverse(nextRow, nextCol, direction);
      return;
    }

    // Check for lighthouse
    const lighthouse = level.lighthouses && level.lighthouses.find(l => l.row === row && l.col === col);
    if (lighthouse) {
      lit[`lighthouse-${row}-${col}`] = true;
      return;
    }

    // Check for piece at this cell
    const piece = level.pieces && level.pieces.find(p => p.row === row && p.col === col);
    if (piece) {
      // Rock/reef blocks light
      if (piece.type === 'rock' || piece.type === 'reef') {
        return;
      }

      // Mirror and reverse mirror reflect
      if (piece.type === 'slimirror' || piece.type === 'reverse-slimirror') {
        const effectiveOrientation = getEffectiveOrientation(row, col);
        if (effectiveOrientation) {
          const [newDirection, dRow, dCol] = reflect(direction, effectiveOrientation);
          const nextRow = row + dRow;
          const nextCol = col + dCol;
          traverse(nextRow, nextCol, newDirection);
        }
        return;
      }

      // Splitter: direct beam continues, reflected follows '/' rules
      if (piece.type === 'splitter') {
        // Direct beam continues in same direction
        const nextRow = row + (direction === 'down' ? 1 : direction === 'up' ? -1 : 0);
        const nextCol = col + (direction === 'right' ? 1 : direction === 'left' ? -1 : 0);
        traverse(nextRow, nextCol, direction);

        // Reflected beam follows '/' rules
        const [reflectedDirection, rRow, rCol] = reflect(direction, '/');
        const refNextRow = row + rRow;
        const refNextCol = col + rCol;
        traverse(refNextRow, refNextCol, reflectedDirection);
        return;
      }

      // Filter: only pass if light direction matches filter orientation
      if (piece.type === 'filter') {
        const effectiveOrientation = getEffectiveOrientation(row, col);
        if (effectiveOrientation && direction === effectiveOrientation) {
          const nextRow = row + (direction === 'down' ? 1 : direction === 'up' ? -1 : 0);
          const nextCol = col + (direction === 'right' ? 1 : direction === 'left' ? -1 : 0);
          traverse(nextRow, nextCol, direction);
        }
        return;
      }

      // Unknown piece type: block
      return;
    }

    // Empty cell: continue in same direction
    const nextRow = row + (direction === 'down' ? 1 : direction === 'up' ? -1 : 0);
    const nextCol = col + (direction === 'right' ? 1 : direction === 'left' ? -1 : 0);
    traverse(nextRow, nextCol, direction);
  }

  // Start traversal from source
  traverse(level.source.row, level.source.col, level.source.direction);

  // Check solved: all crystals and lighthouses lit
  const litValues = Object.values(lit);
  const allLit = litValues.length > 0 && litValues.every(v => v);
  const solved = allLit;

  return { segments, lit, solved };
}

module.exports = { calculateLightPath };