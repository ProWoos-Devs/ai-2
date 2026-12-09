AI-2 can work out a route between two places with no internet connection: on foot, by bicycle or by car, with the distance, the time and every turn by its street or path name. It needs the map of the region, built once on your own computer.

## Get a map region

Every region Geofabrik offers as a download can be built on your own computer:

```
ai-2 maps available finland      the regions whose path or name holds a word
ai-2 maps build europe/finland   build one and install it
ai-2 maps list                   the regions on this computer
ai-2 maps remove finland         delete one again
```

The path is the region's place on Geofabrik's download server. `ai-2 maps available` reads Geofabrik's list from AI-2 itself, so it works offline, and `ai-2 route` names the region to build when a place lies outside every region you have. The build downloads the region's OpenStreetMap data from Geofabrik, the place names of its country from GeoNames and Valhalla's tile builder (38 MB, checked against the checksum AI-2 carries), then works out the routing data and installs the region. The first build also installs the routing engine, the `ai2-valhalla` package, so sudo asks for your password once. Building needs the internet for those downloads and takes a while. On a 2011 laptop with 4 GB of memory, Madrid (81 MB of map data) took four and a half minutes and at most 805 MiB of memory, and Andalucía (199 MB) 15 minutes and 1,258 MiB. The time and the memory grow with the size of the map data. The build stops by itself when the computer runs low on memory, and what it downloaded stays, so the same command goes on from there. A region that spans countries (for example `europe/alps`) needs `--country` with the two letters of the country whose place names go with it.

## Ask for a route

In a terminal:

```
ai-2 route "Vivar del Cid" "Burgos"            on foot
ai-2 route "Vivar del Cid" "Burgos" --bike     by bicycle
ai-2 route "Ponferrada" "Soria" --car          by car
```

In **AI-2 Chat**, ask the way you would ask a person, in English, Spanish, German or Polish:

* How far is it from Vivar del Cid to Burgos on foot?
* ¿Cómo llego de Vivar del Cid a Burgos en bici?
* Wie weit ist es von Burgos nach León mit dem Auto?

Chat answers a route question with the same engine and the same map, never with the AI model. It knows a route question by "from ... to ..." with two places on the map and a word about going there, such as route, far, walk, ruta, Weg or trasa. A town anywhere in the world with at least 1,000 people counts too, written with a capital, even when no map is installed: the answer then names the region to build, for example `ai-2 maps build europe/finland` for "How far is it from Helsinki to Espoo?", instead of the AI model making up a way. Right after a route, a short follow-up keeps the two places:

* What if I cycle? (the same places by bicycle)
* And back by car? (the other way round, by car)
* And from León? (a new start, the same end)

A question about anything else lets the route go, and Chat goes back to the Knowledge Packs and the AI model.

Chat also answers which maps there are: "What routes are available?", "Which maps do I have?", "¿Qué mapas hay?" or "Welche Karten sind installiert?" gets the regions on this computer with the date of their data, a route question to try between two towns of one of them, and how to add a region. That answer comes from AI-2 itself too, not from the AI model. It is given only to a short question made of such words alone, so "what maps are there of Middle Earth?" goes to the Knowledge Packs and the AI model as before.

## What the answer says

The first line gives the distance and the time. Then come the turns, in the language of the desktop: English, Spanish, German or Polish. The lines AI-2 adds around them are in English, Spanish or German.

Every answer ends with the date of the map data and the credits. Roads change, so a route is only as current as that date.

Each route is also saved as a GPX file, which a GPS or a map app on a phone can open. The files go into `~/.local/share/ai2/routes/`. In the terminal, `--gpx FILE` chooses the file and `--no-gpx` saves none.

Beside it, under the same name, goes a picture of the route, an SVG file that Firefox opens. It shows the line of the way with A at the start and B at the end, a mark every few kilometers, the towns near the way, a scale and north. It is drawn from the route and the region's place list, so it needs no internet. It is a sketch of where the way runs, not a map: the roads around the route are not on it. `--no-picture` saves none.

## Place names

Places come from the region's own list of towns, villages, mountains and other named places (GeoNames). The name you type is matched without regard to accents or capitals, so "leon" finds León. Older or local names work too, such as "Bivar" for Vivar del Cid. A point can also be given as `lat,lon`, for example `42.3408,-3.7040`.

* **Several places with one name.** AI-2 lists them and asks which one. Add the province or region after a comma to say it at once: "Treviño, Burgos".
* **A big town and some small ones with the same name.** When a town has at least ten times the people of any other place of that name, and at least 1,000, AI-2 takes it without asking. The answer then says how to ask for one of the others. "León" is the city, not the hamlets called León.
* **A place outside the map.** The answer gives the `ai-2 maps build` command for the region the place lies in. A place that no installed map lists, or any place when no map is installed, is looked up in AI-2's own list of the world's towns with at least 1,000 people, which needs no internet. When a name fits towns in several countries, the two towns nearest each other are taken, leaving out any that are less than a tenth the size of the largest town of that name: "from Toledo to Madrid" is Toledo in Spain, not in Ohio. Two towns in different regions cannot be routed yet, and the answer says so. A name that an installed map knows only as a building or a spot, and that is a town somewhere else, is taken as the town: with Spain's regions installed, "from Paris to London" is Paris in France, not a building called Paris in Madrid.

## Limits

* **One region at a time.** Both places must be on the same installed region. A route across two regions is not possible yet, and building the other region does not change that. The answer says so, and which of the two maps the computer has.
* **Places cut off by another region.** An enclave whose roads all leave the region's map, such as Treviño (Burgos) inside the Basque Country, cannot be reached, and the answer says why.
* **The map, not the traffic.** Routes come from OpenStreetMap data through the Valhalla routing engine with its own standard settings. They show where roads and paths lead. They do not say whether a road is busy or safe, and they know nothing about traffic, closures or the weather.
* **Chat needs the exact name.** In Chat a misspelled name is not taken as a place, and the question goes on to the Knowledge Packs and the AI model. In the terminal, `ai-2 route` also lists the places whose names begin with what you typed, so you can pick one.

## Credits

Map data (c) OpenStreetMap contributors, under the Open Database License (ODbL 1.0). Place names from GeoNames, under CC BY 4.0. Each region file carries these notices in its `NOTICE.txt`. AI-2's list of the world's towns comes from GeoNames' cities1000 file, under CC BY 4.0, and its region outlines from Geofabrik's download index, (c) Geofabrik GmbH and OpenStreetMap contributors, ODbL 1.0. The routing engine is Valhalla, under the MIT license.

See also [[Commands]] for every option of `ai-2 maps` and `ai-2 route`.
