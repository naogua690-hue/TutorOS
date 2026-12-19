#let inline-media(path, alt, w, h) = box(image(path, alt: alt, width: w, height: h, fit: "contain"))
#let inline-media-placeholder(alt, w, h) = box(width: calc.min(w, 24mm), inset: 2pt,
  stroke: (paint: luma(150), dash: "dashed"), text(size: 8pt, alt))
#let media-placeholder(alt, width, height) = block(width: width, height: height,
  stroke: (paint: luma(155), dash: "dashed"), align(center + horizon, alt))
#let media-figure(path, alt, caption, width, height, position) = align(position)[
  #if path == none { media-placeholder(alt, width, height) } else {
    image(path, width: width, height: height, fit: "contain", alt: alt)
  }
  #if caption != none { align(center, text(size: 0.88em, caption)) }
]
