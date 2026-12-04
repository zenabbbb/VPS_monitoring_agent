# Log suggestions

## #1 Fix dropped mongo error text in NearbyRest/NearbyMus/NearbyCinema logs (code, proposed)
- service: attractions
- why: Final revision: the edits now only replace the three already-existing log.Error() statements (no new code paths, no new branches, no import changes). The current code is log.Error().Msgf("Failed get hotels: ", err): err is a format argument but the format string has no %v verb, so the real mongo error text never appears in the journal; the handler then continues with lat=0/lon=0 and silently returns 0 attractions. The replacement captures the error with .Err(err), adds hotelId, and names the handler - identical control flow. This lets a Monitoring Agent see the actual mongo error (connection timeout, auth failure, timeout) whenever a Nearby* call returns empty because the hotel lookup failed.

```diff
diff --git a/services/attractions/server.go b/services/attractions/server.go
--- a/services/attractions/server.go
+++ b/services/attractions/server.go
@@ -117,7 +117,7 @@
 
 	curr, err := c.Find(context.TODO(), bson.M{"hotelId": req.HotelId})
 	if err != nil {
-		log.Error().Msgf("Failed get hotels: ", err)
+		log.Error().Err(err).Str("hotelId", req.HotelId).Msg("NearbyRest: failed get hotels (continuing with zero coordinates)")
 	}
 	var hotelReqs []point
 	curr.All(context.TODO(), &hotelReqs)
@@ -154,7 +154,7 @@
 
 	curr, err := c.Find(context.TODO(), bson.M{"hotelId": req.HotelId})
 	if err != nil {
-		log.Error().Msgf("Failed get hotels: ", err)
+		log.Error().Err(err).Str("hotelId", req.HotelId).Msg("NearbyMus: failed get hotels (continuing with zero coordinates)")
 	}
 	var hotelReqs []point
 	curr.All(context.TODO(), &hotelReqs)
@@ -191,7 +191,7 @@
 
 	curr, err := c.Find(context.TODO(), bson.M{"hotelId": req.HotelId})
 	if err != nil {
-		log.Error().Msgf("Failed get hotels: ", err)
+		log.Error().Err(err).Str("hotelId", req.HotelId).Msg("NearbyCinema: failed get hotels (continuing with zero coordinates)")
 	}
 	var hotelReqs []point
 	curr.All(context.TODO(), &hotelReqs)
```

## #11 Log the MakeReservation error on the /reservation (booking) path (code, proposed)
- service: frontend
- why: The checkout path (/reservation) currently swallows the MakeReservation gRPC error: on failure it does http.Error(w, err.Error(), 500) with NO server-side log. The shared obs.HTTP wrapper only records that a 500 happened (route=/reservation, status=500) — not WHY (downstream timeout, reservation service down, unavailable, etc.). At the default log level (info, from tune/setting.go) the per-request handler lines are Trace-level and suppressed, so a failed booking leaves only an opaque 500 with no reason in journald. Logging the gRPC error plus the booking identifiers makes intermittent checkout failures diagnosable.

```diff
diff --git a/services/frontend/server.go b/services/frontend/server.go
--- a/services/frontend/server.go
+++ b/services/frontend/server.go
@@ -693,6 +693,8 @@
 		RoomNumber:   int32(numberOfRoom),
 	})
 	if err != nil {
+		log.Error().Str("hotelId", hotelId).Str("inDate", inDate).Str("outDate", outDate).
+			Int("rooms", numberOfRoom).Msgf("MakeReservation failed: %v", err)
 		http.Error(w, err.Error(), http.StatusInternalServerError)
 		return
 	}
```

## #2 geo: log real mongo error + index point count at startup (log-only) (code, proposed)
- service: geo
- why: Pure log-only change: adds the missing %v to two existing error messages (currently the real mongo error text is dropped) and adds one Info line with the number of points loaded into the in-memory index. No control flow or behavior changes. Every Nearby answer comes from this index, built once at startup; if the mongo read fails or the collection is empty the service still starts, registers healthy in Consul and silently returns 0 hotels for every request. The dropped error plus a loaded-point count in journald makes an empty or stale geo index immediately diagnosable.

```diff
diff --git a/services/geo/server.go b/services/geo/server.go
--- a/services/geo/server.go
+++ b/services/geo/server.go
@@ -142,13 +142,13 @@
 	collection := client.Database("geo-db").Collection("geo")
 	curr, err := collection.Find(context.TODO(), bson.D{})
 	if err != nil {
-		log.Error().Msgf("Failed get geo data: ", err)
+		log.Error().Msgf("Failed get geo data: %v", err)
 	}
 
 	var points []*point
 	curr.All(context.TODO(), &points)
 	if err != nil {
-		log.Error().Msgf("Failed get geo data: ", err)
+		log.Error().Msgf("Failed get geo data: %v", err)
 	}
 
 	// add points to index
@@ -156,6 +156,7 @@
 	for _, point := range points {
 		index.Add(point)
 	}
+	log.Info().Int("points", len(points)).Msg("geo index built from geo-db.geo")
 
 	return index
 }
```

## #3 profile: log real error text on mongo FindOne / marshal failure in GetProfiles (code, proposed)
- service: profile
- why: Both error paths drop the actual error text: Msgf has no %v for the err argument, so a Mongo FindOne failure only logs "Failed get hotels data: " with no cause, while the handler silently appends a nil hotel and caches "null" in memcached (server.go:145,155) with no error ever returned to the caller. Restoring the error text (and the hotel id) lets the monitoring agent distinguish "hotel id not found" (expected) from a real mongo failure (root cause) in journalctl -u hotel@profile. Same bug class as code suggestion #1 (attractions).

```diff
diff --git a/services/profile/server.go b/services/profile/server.go
--- a/services/profile/server.go
+++ b/services/profile/server.go
@@ -138,7 +138,7 @@
 				mongoSpan.Finish()
 
 				if err != nil {
-					log.Error().Msgf("Failed get hotels data: ", err)
+					log.Error().Msgf("Failed to get hotel profile [id: %v]: %v", hotelId, err)
 				}
 
 				mutex.Lock()
@@ -147,7 +147,7 @@
 
 				profJson, err := json.Marshal(hotelProf)
 				if err != nil {
-					log.Error().Msgf("Failed to marshal hotel [id: %v] with err:", hotelProf.Id, err)
+					log.Error().Msgf("Failed to marshal hotel [id: %v]: %v", hotelProf.Id, err)
 				}
 				memcStr := string(profJson)
```

## #4 Log the MongoDB error text on the GetRates cache-miss path (log-only) (code, proposed)
- service: rate
- why: In GetRates, both Mongo error checks call log.Error().Msgf("Failed get rate data: ", err) but the format string has no %v, so the actual error text is silently dropped from journald. This is a pure logging fix: only the format string and an added Str("hotelId", id) field change; control flow (Find, the always-called curr.All, and the later log.Panic on stale err) is untouched. When a cache-miss MongoDB read fails the handler otherwise returns a partial/empty rate list with no diagnosable line while the service stays consul-healthy. Capturing the error text + hotelId helps root-cause intermittent empty/partial rate responses.

```diff
diff --git a/services/rate/server.go b/services/rate/server.go
--- a/services/rate/server.go
+++ b/services/rate/server.go
@@ -146,13 +146,13 @@
 				collection := s.MongoClient.Database("rate-db").Collection("inventory")
 				curr, err := collection.Find(context.TODO(), bson.D{})
 				if err != nil {
-					log.Error().Msgf("Failed get rate data: ", err)
+					log.Error().Str("hotelId", id).Msgf("Failed get rate data (Find): %v", err)
 				}
 
 				tmpRatePlans := make(RatePlans, 0)
 				curr.All(context.TODO(), &tmpRatePlans)
 				if err != nil {
-					log.Error().Msgf("Failed get rate data: ", err)
+					log.Error().Str("hotelId", id).Msgf("Failed get rate data (All): %v", err)
 				}
 
 				mongoSpan.Finish()
```

## #5 Include the Mongo error text in loadRecommendations startup log lines (code, proposed)
- service: recommendation
- why: loadRecommendations (services/recommendation/server.go:114) fills the in-memory hotels map once at startup. Both error branches call log.Error().Msgf("Failed get hotels data: ", err) — the err argument is passed but the format string has no %v, so the error text never reaches journald. If Mongo is unreachable or returns an error at startup, the service stays consul-healthy and answers GetRecommendations with empty HotelIds, and the root cause is invisible in the logs (there is no per-request DB traffic, so metrics show nothing either). Interpolating %v makes a failed/stale startup load diagnosable from journalctl -u hotel@recommendation. Same fix pattern as the accepted log-only edits for geo, profile and rate. No program behavior changes.

```diff
diff --git a/services/recommendation/server.go b/services/recommendation/server.go
--- a/services/recommendation/server.go
+++ b/services/recommendation/server.go
@@ -115,13 +115,13 @@
 	collection := client.Database("recommendation-db").Collection("recommendation")
 	curr, err := collection.Find(context.TODO(), bson.D{})
 	if err != nil {
-		log.Error().Msgf("Failed get hotels data: ", err)
+		log.Error().Msgf("Failed get hotels data (Find): %v", err)
 	}
 
 	var hotels []Hotel
 	curr.All(context.TODO(), &hotels)
 	if err != nil {
-		log.Error().Msgf("Failed get hotels data: ", err)
+		log.Error().Msgf("Failed get hotels data (All): %v", err)
 	}
 
 	profiles := make(map[string]Hotel)
```

## #6 Log the actual Mongo error text in reservation handlers (dropped by Msgf with no format verb) (code, proposed)
- service: reservation
- why: In services/reservation/server.go, three failure sites call log.Error().Msgf("Failed get reservation data: ", err) / ...("Failed get reservation number data: ", err) where the error value is passed positionally but the format string has no %v verb, so the Mongo error text is silently dropped from journald. When reservation-db (vps3:27021) fails, the handler then proceeds, the nil cursor panics, obs.ServerInterceptor recovers it and returns codes.Internal to the caller (visible as grpc_server_requests_total{code="Internal"}), but the root-cause Mongo error is never in the logs. Adding %v makes connection/timeout/permission failures on the booking and availability path diagnosable. Same dropped-error pattern as geo/profile/rate/recommendation (4th and 5th instance).

```diff
diff --git a/services/reservation/server.go b/services/reservation/server.go
--- a/services/reservation/server.go
+++ b/services/reservation/server.go
@@ -135,7 +135,7 @@
 			filter := bson.D{{"hotelId", hotelId}, {"inDate", indate}, {"outDate", outdate}}
 			curr, err := resCollection.Find(context.TODO(), filter)
 			if err != nil {
-				log.Error().Msgf("Failed get reservation data: ", err)
+				log.Error().Msgf("Failed get reservation data: %v", err)
 			}
 			curr.All(context.TODO(), &reserve)
 			if err != nil {
@@ -270,11 +270,11 @@
 		capMongoSpan.SetTag("span.kind", "client")
 		curr, err := numCollection.Find(context.TODO(), bson.D{{"$in", queryMissKeys}})
 		if err != nil {
-			log.Error().Msgf("Failed get reservation number data: ", err)
+			log.Error().Msgf("Failed get reservation number data: %v", err)
 		}
 		curr.All(context.TODO(), &nums)
 		if err != nil {
-			log.Error().Msgf("Failed get reservation number data: ", err)
+			log.Error().Msgf("Failed get reservation number data: %v", err)
 		}
 		capMongoSpan.Finish()
 		if err != nil {
@@ -368,11 +368,11 @@
 					reserveMongoSpan.SetTag("span.kind", "client")
 					curr, err := resCollection.Find(context.TODO(), filter)
 					if err != nil {
-						log.Error().Msgf("Failed get reservation data: ", err)
+						log.Error().Msgf("Failed get reservation data: %v", err)
 					}
 					curr.All(context.TODO(), &reserve)
 					if err != nil {
-						log.Error().Msgf("Failed get reservation data: ", err)
+						log.Error().Msgf("Failed get reservation data: %v", err)
 					}
 					reserveMongoSpan.Finish()
```

## #7 Review: include Mongo error text in GetReviews failure logs (two Msgf calls drop it) (code, proposed)
- service: review
- why: In GetReviews (services/review/server.go:137,144) both Mongo error logs use Msgf with a format string that has no %v, so the actual error text is dropped from the log (and err is never returned to the caller). Worse, after a Mongo Find failure the empty review list is marshalled and cached forever under key=<hotelId> (no TTL), so the service then silently serves 'No Reviews' with no useful log line and no error metric (only app_log_messages_total error counter increments). The missing error text makes it impossible to tell connection drops, auth failures apart from timeouts when reviews vanish. Also the marshal error at :159-160 has the same shape (format lacks a trailing %v slot order issue is minor, err IS passed there) - fixed the two Mongo sites which are the real gaps.

```diff
diff --git a/services/review/server.go b/services/review/server.go
--- a/services/review/server.go
+++ b/services/review/server.go
@@ -134,14 +134,14 @@
 
 			curr, err := c.Find(context.TODO(), bson.M{"hotelId": hotelId})
 			if err != nil {
-				log.Error().Msgf("Failed get reviews: ", err)
+				log.Error().Msgf("Failed get reviews for hotel [%v]: %v", hotelId, err)
 			}
 
 			var reviewHelpers []ReviewHelper
 			//err = c.Find(bson.M{"hotelId": hotelId}).All(&reviewHelpers)
 			curr.All(context.TODO(), &reviewHelpers)
 			if err != nil {
-				log.Error().Msgf("Failed get hotels data: ", err)
+				log.Error().Msgf("Failed cursor All for reviews hotel [%v]: %v", hotelId, err)
 			}
 
 			for _, reviewHelper := range reviewHelpers {
```

## #9 Log which downstream (geo vs rate) failed in Search.Nearby (code, proposed)
- service: search
- why: When Nearby fails, the only log line is obs.ServerInterceptor's bare "request failed" (method=/search.Search/Nearby + code), which cannot tell a geo failure from a rate failure. Nearby Unavailable/Canceled codes are live-observed in metrics. These two lines name which downstream call (geo or rate) failed and log only its gRPC status code (no error body, no coordinates, no dates), so an investigator grepping journalctl -u hotel@search can immediately tell which service is down without cross-referencing grpc_client_requests_total. Only status is imported (it is used); codes is not needed.

```diff
diff --git a/services/search/server.go b/services/search/server.go
--- a/services/search/server.go
+++ b/services/search/server.go
@@ -20,6 +20,7 @@
 	context "golang.org/x/net/context"
 	"google.golang.org/grpc"
 	"google.golang.org/grpc/keepalive"
+	"google.golang.org/grpc/status"
 )
 
 const name = "srv-search"
@@ -137,6 +138,7 @@
 		Lon: req.Lon,
 	})
 	if err != nil {
+		log.Error().Str("downstream", "geo").Str("code", status.Code(err).String()).Msg("geo.Nearby failed")
 		return nil, err
 	}
 
@@ -151,6 +153,7 @@
 		OutDate:  req.OutDate,
 	})
 	if err != nil {
+		log.Error().Str("downstream", "rate").Str("code", status.Code(err).String()).Msg("rate.GetRates failed")
 		return nil, err
 	}
```

## #10 loadUsers: Msgf drops Mongo error text (no %v verb) (code, proposed)
- service: user
- why: loadUsers (services/user/server.go:109) logs errors with Msgf("Failed get users data: ", err) - no %v format verb - so the Mongo error text is discarded in both branches. This is a log-only change (identical control flow, only the format string gains a %v); no program behavior changes. Because this service loads all users into an in-memory snapshot at startup and serves CheckUser entirely from that map, a silent read failure would leave a partial/empty user map and cause wrong login outcomes with no diagnosable log line. Logging the real error text lets the Monitoring Agent attribute "logins always fail after restart" to a Mongo read failure.

```diff
diff --git a/services/user/server.go b/services/user/server.go
--- a/services/user/server.go
+++ b/services/user/server.go
@@ -110,13 +110,13 @@
 	collection := client.Database("user-db").Collection("user")
 	curr, err := collection.Find(context.TODO(), bson.D{})
 	if err != nil {
-		log.Error().Msgf("Failed get users data: ", err)
+		log.Error().Msgf("Failed get users data: %v", err)
 	}
 
 	var users []User
 	curr.All(context.TODO(), &users)
 	if err != nil {
-		log.Error().Msgf("Failed get users data: ", err)
+		log.Error().Msgf("Failed get users data (cursor): %v", err)
 	}
 
 	res := make(map[string]string)
```
