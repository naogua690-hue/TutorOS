#import "exam_wrapper.typ": exam-wrapper
#let notebook(title, paper-size, binding, size, note-width, body) = {
  show: exam-wrapper.with(title, paper-size, binding, size,
    margins: (left: if binding { 30mm } else { 17mm }, right: note-width + 17mm, top: 18mm, bottom: 19mm))
  // The note lane stays on the physical right, including even pages.
  set page(margin: (left: if binding { 30mm } else { 17mm }, right: note-width + 17mm,
                    top: 18mm, bottom: 19mm), foreground: place(top + right, dx: -9mm, dy: 19mm,
    block(width: note-width, inset: (left: 4mm), stroke: (left: 0.5pt + luma(190)))[
      #text(size: 9pt, fill: luma(85))[复盘批注]
      #for i in range(int(calc.floor((paper-size.at(1) - 55mm) / 9mm))) {
        block(height: 9mm, width: 100%, spacing: 0pt, stroke: (bottom: (paint: luma(195), dash: "dashed", thickness: 0.45pt)))
      }
    ]))
  body
}
// Keep short choices together. Oversized questions retain normal page breaks.
#let notebook-choice(body) = layout(size => {
  let fits = measure(body, width: size.width).height <= page.height - 37mm
  block(width: 100%, breakable: not fits, body)
})
#let variant(body) = block(width: 100%, inset: 7pt, stroke: (left: 2pt + rgb("#63817c")), fill: rgb("#f2f6f4"))[
  #block(sticky: true, strong[变式对照])
  #body
]
