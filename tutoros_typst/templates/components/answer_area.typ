#let answer-area(kind, lines, height-mm: none, prompt-label: none, columns: none) = {
  if kind == "none" { return }
  if prompt-label != none { block(sticky: true, prompt-label) }
  let height = if height-mm == none { lines * 7mm } else { height-mm }
  let rule = 0.5pt + luma(155)
  if kind == "box" { block(width: 100%, height: height, stroke: rule) }
  else if kind == "lines" {
    for i in range(lines) { block(width: 100%, height: height / lines, spacing: 0pt, stroke: (bottom: rule)) }
    v(5pt)
  } else if columns != none {
    align(center, table(columns: (height / lines,) * columns, rows: height / lines, inset: 0pt,
      stroke: rule, ..(([],) * (columns * lines))))
  } else {
    layout(size => {
      let n = calc.max(1, int(calc.floor(size.width / 7mm)))
      table(columns: (1fr,) * n, rows: height / lines, inset: 0pt, stroke: rule, ..(([],) * (n * lines)))
    })
  }
}
