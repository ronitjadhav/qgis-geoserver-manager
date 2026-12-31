# CHANGELOG

The format follows [Keep a Changelog](https://keepachangelog.com/), and the versions follow [Semantic Versioning](https://semver.org/).

## Unreleased

- **Fixed.** Deleting a layer or a coverage store called `a+b` deleted the one
  called `a b`, when the workspace had both. The edits of a datastore with a
  plus sign in its name were refused.
- **Fixed.** On GeoServer Cloud, a layer, layer group, style or store with a
  space in its name did not open. It could not be saved or deleted either.
- **Changed.** Lists load faster from a GeoServer that uses HTTPS or is far
  away. The requests of a list now share their connections. Before, each one
  opened its own.
- **Fixed.** **Add to QGIS** and **Preview** find a layer right after it is
  published. QGIS kept the earlier list of the workspace's layers, for WFS a
  minute and for WMTS a day, so the new layer was "not found".
- **Fixed.** A layer or a layer group added as WMS comes in the CRS of the
  project, when GeoServer can draw it there. It always came in EPSG:4326, so
  QGIS stretched its labels and broke its thin lines.
- **Fixed.** A layer added as WMTS takes an image format and a gridset that its
  tile cache has. It always asked for PNG in EPSG:900913. So a layer cached
  only as JPEG, or only in a national grid, was added and stayed empty.
- **Fixed.** A gridset that **Add a Gridset** made for a CRS with the north
  first, such as EPSG:3035 or EPSG:31467, stayed empty in QGIS. Delete such a
  gridset and add it again. Until then, **Add to QGIS** takes another one.
- **Fixed.** A preview that stays white says why. GeoServer's reason, such as a
  style that uses an attribute the layer does not have, was in QGIS's log only.
  A layer that did not load gave the same words for each reason.
- **Fixed.** The legend of a style no longer depends on a layer. When the first
  layer of the workspace had a database that did not answer, each legend took
  25 seconds and ended in a Java error.
- **Fixed.** **Preview** and **Add to QGIS** load a layer with an `&` in its name.
- **Fixed.** **Publish a Layer** kept the name of the first project layer when
  you picked another one. With **Replace**, the picked layer then overwrote
  the first one. The name now follows the picked layer, until you type your
  own. The title, the abstract and the keywords do so too. Before, the plugin
  did not take them from QGIS.
- **Fixed.** After a **Replace**, maps made of cached tiles still showed the
  old data. The plugin now empties the tile cache of the layer.
- **Fixed.** With a field name such as `Pop 2020`, a layer was published
  without a warning, and WFS clients such as QGIS could not read it. A
  warning now names the fields to rename.
- **Fixed.** After a cancelled **Replace**, the message said that the data
  file was gone. Behind some proxies the layer still works, and the message
  now allows for that.
- **Fixed.** QGIS no longer freezes while a large project layer is written to
  a file before its upload. A box shows the progress, and its **Cancel** stops
  the export.
- **Changed.** A raster is written to a GeoTIFF with all processors of the
  computer. That takes less than half the time on four of them.
- **Fixed.** A layer whose field `fid` repeats or holds text is published, with
  `fid` as an attribute. It was refused after a merge or a split, or with one
  new feature that was not saved.
- **Fixed.** A GeoTIFF with its position or its CRS in a file beside it
  (`.aux.xml`, `.tfw`) is published where QGIS shows it. GeoServer refused it
  with an HTTP 500, or published it somewhere else.
- **Fixed.** GeoServer draws the hatched fills, the marker shapes and the
  layer opacity of a style from QGIS. Hatches were empty, the opacity was
  lost, and a half circle made every map of the layer an error. A marker
  shape GeoServer does not know, such as a heart, is now refused by name.
- **Fixed.** A style from QGIS that loses something on the way says so: sizes
  in map units, data-defined values, the opacity of a symbol, dense patterns.
- **Fixed.** Apply style shows the hatched fills of a style as lines in QGIS.
  They were dots. The opacity of the style replaces the one of the layer.
- **Fixed.** **Push style to GeoServer…** no longer takes a WMS, WMTS or XYZ
  layer. It uploaded an empty style and reported a success, and GeoServer then
  drew nothing for the layer.
- **Fixed.** Push style and Apply style find a layer under the name Publish
  gave it: *Cycle routes (2024)* is `Cycle_routes_2024` on the server.
- **Fixed.** When GeoServer is down behind a web server (HTTP 502, 503 or 504),
  the message says so. It said "Check the URL in Settings", but the URL was right.
- **Fixed.** A save whose answer was lost says that GeoServer may have made the
  change. It said only "Failed", and the second try then said "already exists".
- **Fixed.** An upload that the web server in front of GeoServer finds too large
  (HTTP 413) says who can raise the limit.
- **Fixed.** Accents in a message from GeoServer are readable. *Forêt* was
  *ForÃªt*.
- **Fixed.** A time or elevation reference value that GeoServer cannot read was
  saved, and the layer then left the capabilities. The form now refuses such a
  value, and says how to write it.
- **Fixed.** The **Time** and **Elevation** tabs show GeoServer's own default
  when the layer has no other. They showed the smallest value, and the next
  save stored it. The map then went from the newest day to the oldest.
- **Fixed.** A save of a workspace that was deleted while its form was open
  changed the service settings of the whole server. The form now refuses it.
- **Fixed.** A workspace edit that GeoServer refuses says "saved" only when a
  part of it was.
- **Fixed.** A shapefile datastore with a wrong path says so when you save it.
  **Reset** says so too, for each store that GeoServer cannot open.
- **Fixed.** When GeoServer cannot open a datastore, **Publish a Layer** says
  why its list of tables is empty.
- **Changed.** A list that loads again, after a save, an upload or a
  **Refresh**, keeps your search, your page and the row you selected. It went
  back to the first page, and most often lost the search.
- **Changed.** The search takes more than one word, and full names such as
  `topp:states`. It also says when it did not look at every column yet. If no
  row matches, press Enter to search them all.
- **Fixed.** Ctrl+click and Shift+click on a name select the row. Each click
  opened a form too.
- **Fixed.** The Tab key goes from the list to the buttons of its rows, as the
  guide says. It never left the list.
- **Fixed.** Hold the mouse over any cell to read all of its text. A name that
  its column cut short showed only "Click to open".
- **Fixed.** A list that did not load says so. The line under it said
  "Nothing here yet".
- **Fixed.** The window no longer stays in front of QGIS. You can minimise and
  maximise it, and click QGIS to bring the map forward.
- **Fixed.** A message shows all of its text, up to six lines. The reason of a
  refused delete was on the second line, which was cut.
- **Changed.** Messages appear under the table. They appeared above it and
  moved every row, so a click could hit another row.
- **Fixed.** An error about the connection or a store closes when the next try
  works. It came back under a green "Connected". A warning about a store names
  its workspace too.
- **Fixed.** In a narrow window, no button is cut and the search box stays
  inside. That happened on **Tile Cache**, in French and German at the normal
  size too.
- **Fixed.** The selected entry of the list on the left does not jump to the
  right.
- **Fixed.** The help texts of the forms can be read in the dark themes of QGIS,
  *Night Mapping* and *Blend of Gray*. They had almost the colour of the window.
- **Fixed.** In a form, **Tab** goes to the next field, except in a code editor.
  It typed a tab into an abstract, and never came out of a list of keywords, a
  table or the parameters of a store.
- **Fixed.** A form grows when a choice shows more fields, such as the type of a
  datastore. They were below its lower edge.
- **Fixed.** The **Style** column of a new layer group shows the style. It was a
  few letters wide after you added a layer.
- **Changed.** The editors for a SQL view, for a pasted style and for the
  parameter filters of a tile cache use the height of the form. They stopped at
  a few lines, however large the form was.
- **Changed.** A click on the label of a check box ticks it, and a screen reader
  gets the label and the help text of each field.
- **Changed.** While a file uploads, the **Refresh** button says **Cancel the
  upload**. In another tab that was still loading it said **Cancel**, and a
  click stopped the upload.
- **Changed.** The **Waiting for GeoServer** box shows how far a long read is,
  such as a sort of a list with many layers.
- **Fixed.** The save of a layer group with many styles is faster: it reads the
  list of styles, and no longer each style. With 10 styles on a server 50
  ms away, a new group is in the list after 1.1 seconds instead of 3.0.
- **Changed.** **Create a Layer Group** offers the layers, groups and styles
  of the chosen workspace, and the global ones. It offered the layers of every
  workspace, and none of the workspace's own styles.
- **Changed.** **Upload a Style** suggests the name of the file or the layer.
- **Changed.** A form that adds a store or publishes a layer starts in the
  workspace of the last form you saved.
- **Fixed.** Most forms lost what was typed when GeoServer refused the save, or
  when the connection was cut. Examples are a new datastore with its password,
  a layer group and the server's settings. The form now opens again as it was
  left, with the reason in it. Only a failed upload still reports in the
  message bar.
- **Fixed.** A layer or a raster published from QGIS while another upload runs
  keeps its form, and says so there.
- **Fixed.** When the answer to the **Start** of a tile cache task is lost, the
  task list opens and shows if the task runs. A second **Start** ran it twice.
- **Fixed.** When GeoServer takes a style but does not make it the default of
  the layer, the message says so. It said that the upload had failed.
- **Fixed.** Every save of a SQL view's layer wrote its query again when the
  query had Windows line ends, as GeoServer's web interface stores it. That
  removed a change that someone else made to the query in between.
- **Fixed.** After the network dropped, a Refresh could take up to two minutes
  to fill the list, because it waited for lost requests. It no longer waits
  for them when nothing came back for 10 seconds.
- **Fixed.** GeoServer Cloud 3.0.3 is recognised. The plugin took it for a
  GeoServer, so what it does differently for Cloud was missing.

## 1.1.0 - 2026-12-03

- **Changed.** Every tab is now tested each week against the latest GeoServer
  2.x and 3.x releases. The tests start with 2.28.6 and 3.0.2.
- **Added.** A security policy: report a vulnerability privately, on GitHub
  or by email, as `SECURITY.md` says.
- **Added.** SQL views: publish a layer from one query on a PostGIS store,
  with parameters, and edit its query. A query GeoServer cannot run is put
  back, so the layer keeps working.
- **Added.** Time and elevation dimensions on a vector layer, on the **Time**
  and **Elevation** tabs of its edit form.
- **Added.** Gridsets of your own in the Tile Cache tab: view them, add one
  for any CRS, and delete one no layer uses.
- **Fixed.** On GeoServer Cloud, **Seed or truncate…** opens: it read a
  gridset through a path Cloud's gateway refuses.
- **Fixed.** On GeoServer Cloud, **Add to QGIS** as WMTS finds the layer.
- **Added.** On GeoServer Cloud, a changed namespace URI says that WFS needs
  a catalog reload.
- **Changed.** GeoServer Cloud 2.28.6 and 3.0.2 are tested every week, with
  both catalogs.
- **Fixed.** A CQL filter GeoServer cannot read was saved, and the layer then
  answered no request at all. The form now asks GeoServer first, and keeps
  the filter on screen when it is refused.
- **Fixed.** A save GeoServer refused after the form closed took the typed
  text with it. That was a style's document, a pasted style, a SQL view's
  query or a layer's edits. The form opens again with what was typed. When
  only part of a save landed, such as a style's document but not its new
  name, the tab reloads and says which part. A style document that is not
  well-formed is refused before the form closes.
- **Fixed.** A new coverage store or cascaded store GeoServer cannot open
  says so when it is created, as an edited one did.
- **Fixed.** Publishing a coverage or a cascaded layer under a layer name the
  workspace holds is refused in the form, not after it closed.
- **Added.** The whole interface in French and in German. The plugin follows
  the language of QGIS.
- **Fixed.** On a QGIS whose Python has the simplejson package (OSGeo4W's
  `qgis-full-free` set installs it), every Add form refused a new name with
  "GeoServer answered with something that is not its REST API": GeoServer's
  text answer for a missing resource was read as a broken one.
- **Fixed.** The datastore form took a workspace name with a slash, a
  question mark, a hash or a percent sign, which the paths cannot carry; it
  is refused like a store name. A server whose version document has one
  entry connects.
- **Changed.** The Layers tab reads a workspace's WMTS stores once per
  listing, not once per cascaded WMTS layer on the page.
- **Fixed.** A style applied from GeoServer could name a file of your
  machine as an icon. QGIS then opened that file, and a push of the layer's
  style uploaded it beside the style, where GeoServer serves it without a
  login. An icon of a server's style now comes from the server only.
- **Fixed.** Text from the server shows as plain text. A link in the log
  location or in an error was a live link in the Server tab's boxes. *Save
  to disk* suggests the style's file name without the server's folders.
- **Fixed.** Editing a layer group, setting a layer's styles, or pushing a
  style as a layer's default emptied its authority URLs and identifiers,
  which INSPIRE services publish. They are kept.
- **Fixed.** A layer with no projection policy, saved without a change, got
  FORCE_DECLARED and recomputed bounding boxes. 4 of the 5 demo coverages
  have no policy. The form shows "Not set" for them and keeps it.
- **Fixed.** A saved SLD kept only GeoServer's re-encoding of it: its
  comments, any second style and its layout were lost. The SLD is stored as
  written, as GeoServer's own editor stores it. A document GeoServer would
  not store, one that is not an SLD or holds no UserStyle, is refused in the
  editor.
- **Fixed.** A renamed style lost its metadata. A layer, coverage store or
  cascaded store saved without a change rewrote a text that GeoServer's web
  interface wrote with Windows line ends or spaces at its ends. Both are
  kept.
- **Changed.** A request that does not reach GeoServer, after a timeout, a
  refused proxy, an untrusted certificate or a lost connection, is said in
  one sentence in the plugin's language. The QGIS log keeps the network
  library's own text.

## 1.0.0 - 2026-10-08

The first release: a QGIS plugin that manages a GeoServer through its REST
API, built on [python-geoservercloud](https://github.com/camptocamp/python-geoservercloud).
Tested with GeoServer 2.28 and 3.0.

- **Connection.** A settings page with the server URL, the user name and
  password, and *Test connection*. Several saved connections, with a switch
  beside the dialog's status line when there are 2 or more. The password is
  plain text in the QGIS settings by default. A connection can keep it in
  QGIS's encrypted authentication database instead. The plugin follows
  QGIS's proxy settings. A connection that fails says why. The reasons it
  names: a wrong password, an account without rights, a private certificate
  authority, a pasted web address, a server that is not GeoServer.
- **Workspaces.** List, add, edit and delete workspaces. Set the default
  workspace, the isolated flag and the namespace URI. Give a workspace its
  own WMS, WFS, WCS and WMTS settings, or send it back to the global ones.
- **Datastores.** Every datastore type. PostGIS (direct or JNDI), shapefile,
  directory, GeoPackage, PMTiles and Web Feature Server stores have a form of
  their own. Any
  other type takes GeoServer's name and parameters. Add, edit, rename, enable
  or disable, reset and delete. The plugin checks a saved store at once. A
  stored password stays when the form leaves it blank.
- **Coverage stores.** GeoTIFF, COG, ImageMosaic, ArcGrid and WorldImage
  stores: add, edit, reset and delete. Read a coverage's SRS, format, pixel
  size, bounds and bands. Publish a coverage as a layer, or publish a QGIS
  raster layer as a new store.
- **Cascaded stores.** WMS and WMTS stores that proxy another server. Create
  one from a GetCapabilities URL. Publish the layers the remote advertises,
  view and delete the cascaded layers, delete the store.
- **Layers.** Every published layer with its workspace, type, store and
  default style. Publish a table of a datastore with its SRS, title,
  abstract and keywords. Edit a layer's name, title, abstract, keywords,
  SRS, projection policy, enabled and advertised flags, and CQL filter. The
  plugin sends only what changed. Update a layer from its data, set its
  default and additional styles, delete.
- **Layer groups.** Global and per-workspace groups with their mode, layers,
  order, styles, nested groups, Earth Observation root layer and bounds.
  Add, edit and delete them.
- **Styles.** SLD, CSS, YSLD and MBStyle styles, global and per workspace.
  Upload one from pasted text, a file, a zip with its images, or the
  symbology of a QGIS layer. Edit the body in place, rename, copy, save to
  disk, delete. See which layers and groups use a style. The style dialog
  shows the legend.
- **Tile cache.** The cached layers with their gridsets and formats. Edit a
  layer's cache configuration, zoom levels and parameter filters. Seed,
  reseed and truncate part of a cache, and follow or stop the running tasks.
  Stop caching a layer, or cache one again.
- **Server.** The contact details, the global settings, and each service's
  settings with its capabilities URL. The logging profile with the log's
  last lines, and the catalog's reload and reset. Each row also opens
  GeoServer's own page.
- **QGIS both ways.** Add a layer or a layer group to the project as WMS,
  WFS or WMTS. Preview a layer on a map of its own, in the dialog or in a
  browser. Publish a vector or raster layer of the open project, with its
  symbology, after a check of its CRS. Push a QGIS layer's style to
  GeoServer, or apply a GeoServer style to a QGIS layer. Both work from the
  dialog and from the layer tree's context menu.
- **In the dialog.** Loads, uploads and deletes run in the background, and
  *Cancel* stops them. Tables sort, filter and page. A large server lists
  its names at once. The details follow for the page on screen. F5, Ctrl+F,
  Esc and Del work as keyboard shortcuts. Every error says what to do next
  and stays until closed. The colours are readable on dark themes. The
  interface is translatable and ships a partial French locale, plural forms
  included.
