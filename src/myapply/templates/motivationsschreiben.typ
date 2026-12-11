#import "common.typ": accent, header
#let data = json("data.json")
#let labels = data.labels

#set document(title: data.name + " – " + labels.letter, author: data.name)
#set page(paper: "a4", margin: (x: 19mm, y: 17mm))
#set text(font: "Libertinus Serif", size: 11pt, lang: data.lang, fill: rgb("#1b2635"))
#set par(leading: 0.53em, spacing: 0.85em, justify: false)
#show link: set text(fill: accent)
#show link: underline
#show heading.where(level: 1): set text(size: 14pt, weight: "bold", fill: accent)
#show heading.where(level: 1): set block(above: 0.9em, below: 0.6em)

#header(data)

#v(0.7em)
#line(length: 100%, stroke: 0.5pt + accent)
#v(0.8em)

#grid(columns: (1fr, auto), gutter: 5mm, [#data.company · #labels.recipient], data.date)

#heading(level: 1, data.subject)

#labels.greeting

#data.paragraphs.map(par).join()

#v(0.6em)
#labels.closing \
#data.name
