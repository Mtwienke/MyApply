#import "common.typ": accent, header
#let data = json("data.json")
#let labels = data.labels

#set document(title: data.name + " – " + labels.cv, author: data.name)
#set page(paper: "a4", margin: (x: 19mm, y: 17mm), numbering: "1 / 1")
#set text(font: "Libertinus Serif", size: 11pt, lang: data.lang, fill: rgb("#1b2635"))
#set par(leading: 0.53em, spacing: 0.65em)
#set list(indent: 0pt, body-indent: 0.55em, spacing: 0.32em)
#show link: set text(fill: accent)
#show link: underline
#show heading.where(level: 1): set text(size: 14pt, weight: "bold", fill: accent)
#show heading.where(level: 1): set block(above: 0.9em, below: 0.4em)
#show heading.where(level: 2): set text(size: 11.5pt, weight: "bold")
#show heading.where(level: 2): set block(above: 0.85em, below: 0.38em)

#let profile = [
  #header(data)

  #v(0.3em)
  #line(length: 25mm, stroke: 0.6pt + accent)
  #v(0.2em)
  #text(fill: accent, data.summary)
]
#if data.photo != none {
  grid(columns: (1fr, 30mm), gutter: 5mm, align: top, profile,
    image(data.photo, width: 30mm, height: 38mm, fit: "cover", alt: labels.photo))
} else { profile }

#if data.availability != none [
  #strong(labels.availability + ":") #data.availability
]

#let entry(item) = [
  #let title = if item.organization == none { item.title } else { item.title + " · " + item.organization }
  #heading(level: 2, title)
  #if item.period != none [#item.period]
  #if item.links.len() > 0 [
    #if item.period != none [ · ]
    #item.links.map(item => link(item.url, item.label)).join([ · ])
  ]
  #if item.bullets.len() > 0 { list(..item.bullets) }
]

#let section(name, entries) = {
  if entries.len() > 0 {
    heading(level: 1, name)
    for item in entries { entry(item) }
  }
}

#section(labels.roles, data.roles)
#section(labels.education, data.education)
#if data.skills.len() > 0 [
  #heading(level: 1, labels.skills)
  #data.skills.map(item => [
    #if item.category != none [#strong(item.category + ":") ]
    #item.text
  ]).join(linebreak())
]
#if data.at("separate_portfolio_page", default: false) {
  context {
    if counter(page).get().first() == 1 { pagebreak(weak: true) }
  }
}
#if data.at("portfolio_focus", default: "projects") == "engagement" {
  section(labels.engagement, data.engagement)
  section(labels.projects, data.projects)
} else {
  section(labels.projects, data.projects)
  section(labels.engagement, data.engagement)
}
