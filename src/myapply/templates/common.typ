#let accent = rgb("#174a66")

#let header(data) = [
  #title(data.name)
  #if data.headline != none [
    #text(size: 12.5pt, data.headline) \
  ]
  #let contact = data.links.map(item => link(item.url, item.label))
  #if data.email != none {
    contact = (link("mailto:" + data.email, data.email),) + contact
  }
  #contact.join([ · ])
]
