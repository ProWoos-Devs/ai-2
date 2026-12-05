AI-2 can work out a route between two places with no internet connection: on foot, by bicycle or by car, with the distance, the time and every turn by its street or path name. It needs the map of the region, downloaded once.

## Get a map region

```
ai-2 maps list                      the regions on this computer and the ones to download
ai-2 maps pull castilla-y-leon      download, check and install one
```

A region is one file. AI-2 checks it against the SHA-256 in its own catalog and checks every file inside against the region's own list before installing anything. An interrupted download picks up where it stopped. The first `pull` also installs the routing engine, the `ai2-valhalla` package, so sudo asks for your password once.

| Region | Download | Installed | Map data of |
|---|---|---|---|
| Castilla y León (Spain) | 101 MB | 280 MB | 2026-12-01 |

More regions will be added as people ask for them. Ask in [Discussions](https://github.com/ProWoos-Devs/ai-2/discussions) for the region you need.

`ai-2 maps remove castilla-y-leon` deletes a region again.

## Build a region yourself

Any region Geofabrik offers as a download can be built on your own computer:

```
ai-2 maps build europe/spain/madrid
```

The path is the region's place on Geofabrik's download server. `ai-2 maps available spain` lists the regions whose path or name holds a word, and `ai-2 route` names the region to build when a place lies outside every region you have. The build downloads the region's OpenStreetMap data from Geofabrik, the place names of its country from GeoNames and Valhalla's tile builder (38 MB, checked against the checksum AI-2 carries), then works out the routing data and installs the region where `pull` would. Building needs the internet for those downloads and takes a while. On a 2011 laptop with 4 GB of memory, Madrid (81 MB of map data) took four and a half minutes and at most 805 MiB of memory, and Andalucía (199 MB) 15 minutes and 1,258 MiB. The time and the memory grow with the size of the map data. The build stops by itself when the computer runs low on memory, and what it downloaded stays, so the same command goes on from there. A region that spans countries (for example `europe/alps`) needs `--country` with the two letters of the country whose place names go with it.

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

Chat answers a route question with the same engine and the same map, never with the AI model. It knows a route question by "from ... to ..." with two places on the map and a word about going there, such as route, far, walk, ruta, Weg or trasa. Right after a route, a short follow-up keeps the two places:

* What if I cycle? (the same places by bicycle)
* And back by car? (the other way round, by car)
* And from León? (a new start, the same end)

A question about anything else lets the route go, and Chat goes back to the Knowledge Packs and the AI model.

## What the answer says

The first line gives the distance and the time. Then come the turns, in the language of the desktop: English, Spanish, German or Polish. The lines AI-2 adds around them are in English, Spanish or German.

Every answer ends with the date of the map data and the credits. Roads change, so a route is only as current as that date.

Each route is also saved as a GPX file, which a GPS or a map app on a phone can open. The files go into `~/.local/share/ai2/routes/`. In the terminal, `--gpx FILE` chooses the file and `--no-gpx` saves none.

## Place names

Places come from the region's own list of towns, villages, mountains and other named places (GeoNames). The name you type is matched without regard to accents or capitals, so "leon" finds León. Older or local names work too, such as "Bivar" for Vivar del Cid. A point can also be given as `lat,lon`, for example `42.3408,-3.7040`.

* **Several places with one name.** AI-2 lists them and asks which one. Add the province or region after a comma to say it at once: "Treviño, Burgos".
* **A big town and some small ones with the same name.** When a town has at least ten times the people of any other place of that name, and at least 1,000, AI-2 takes it without asking. The answer then says how to ask for one of the others. "León" is the city, not the hamlets called León.
* **A place outside the map.** The answer names the region to download, or gives the `ai-2 maps build` command for the region the place lies in.

## Limits

* **One region at a time.** Both places must be on the same installed region. A route across two regions is not possible yet.
* **Places cut off by another region.** An enclave whose roads all leave the region's map, such as Treviño (Burgos) inside the Basque Country, cannot be reached, and the answer says why.
* **The map, not the traffic.** Routes come from OpenStreetMap data through the Valhalla routing engine with its own standard settings. They show where roads and paths lead. They do not say whether a road is busy or safe, and they know nothing about traffic, closures or the weather.
* **Chat needs the exact name.** In Chat a misspelled name is not taken as a place, and the question goes on to the Knowledge Packs and the AI model. In the terminal, `ai-2 route` also lists the places whose names begin with what you typed, so you can pick one.

## Credits

Map data (c) OpenStreetMap contributors, under the Open Database License (ODbL 1.0). Place names from GeoNames, under CC BY 4.0. Each region file carries these notices in its `NOTICE.txt`. The routing engine is Valhalla, under the MIT license.

See also [[Commands]] for every option of `ai-2 maps` and `ai-2 route`.
