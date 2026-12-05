# Log suggestions

## #9 Add error context logs to /hotels, /recommendations, /review, /reservation gRPC failure paths (code, blocked)
- service: hotel frontend
- why: The gRPC failure paths in /hotels (search.Nearby), /recommendations (recommendation.GetRecommendations), /review (review.GetReviews) and /reservation (reservation.MakeReservation) return the raw error to the client without any log line, so in journalctl a Monitoring Agent sees only obsHTTP's generic "request failed" line with no indication of which backend RPC failed, the hotel id, or the trace id. Adding one error log per failure path (route, hotelId where available, trace id, error text) lets root cause be found directly. Pure log additions, no control-flow change: /review logs the error before the existing (unchanged) code continues and panics on the nil response as today. Note for the developer (not changed): /restaurants, /museums, /cinema dereference the gRPC response before checking err, which panics on RPC failure (recovered to 500 by obs.HTTP).

```diff
diff --git a/services/frontend/server.go b/services/frontend/server.go
--- a/services/frontend/server.go
+++ b/services/frontend/server.go
@@ -242,6 +242,7 @@
 		OutDate: outDate,
 	})
 	if err != nil {
+		log.Error().Str("route", "/hotels").Str("trace", obs.TraceID(ctx)).Msgf("search.Nearby failed: %v", err)
 		http.Error(w, err.Error(), http.StatusInternalServerError)
 		return
 	}
@@ -337,6 +338,7 @@
 		Lon:     float64(lon),
 	})
 	if err != nil {
+		log.Error().Str("route", "/recommendations").Str("trace", obs.TraceID(ctx)).Msgf("recommendation.GetRecommendations failed: %v", err)
 		http.Error(w, err.Error(), http.StatusInternalServerError)
 		return
 	}
@@ -399,6 +401,9 @@
 	revInput := review.Request{HotelId: hotelId}
 
 	revResp, err := s.reviewClient.GetReviews(ctx, &revInput)
+	if err != nil {
+		log.Error().Str("route", "/review").Str("hotelId", hotelId).Msgf("review.GetReviews failed: %v", err)
+	}
 
 	str = "Have reviews = " + strconv.Itoa(len(revResp.Reviews))
 	if len(revResp.Reviews) == 0 {
@@ -693,6 +698,7 @@
 		RoomNumber:   int32(numberOfRoom),
 	})
 	if err != nil {
+		log.Error().Str("route", "/reservation").Str("hotelId", hotelId).Msgf("reservation.MakeReservation failed: %v", err)
 		http.Error(w, err.Error(), http.StatusInternalServerError)
 		return
 	}
```

Blocked: Blocked by Jev:
- may change program behavior (yes = 0.71, limit 0.5)

## #1 Log the actual MongoDB error in GetProfiles cache-miss path (code, proposed)
- service: hotel profile
- why: GetProfiles reads a hotel from profile-db only when memcached misses. On any FindOne failure it calls log.Error().Msgf("Failed get hotels data: ", err) — the format string has no verb, so the `err` argument is dropped and the log line carries no error detail. This hides whether the miss-path failure was a connection timeout, an auth error, or a genuine not-found, which is exactly what's needed to diagnose intermittent profile lookups returning empty/null hotels after a cache miss. The metric mongo_op_duration_seconds (outcome=error) counts the failure but gives no cause. Logging the error plus the hotelId, and distinguishing not-found (mongo.ErrNoDocuments), makes the root cause visible in the journal.

```diff
diff --git a/services/profile/server.go b/services/profile/server.go
--- a/services/profile/server.go
+++ b/services/profile/server.go
@@ -138,7 +138,11 @@
 				mongoSpan.Finish()
 
 				if err != nil {
-					log.Error().Msgf("Failed get hotels data: ", err)
+					if err == mongo.ErrNoDocuments {
+						log.Warn().Str("hotelId", hotelId).Msg("no hotel document found in mongo (cache miss path)")
+					} else {
+						log.Error().Str("hotelId", hotelId).Err(err).Msg("failed to read hotel from mongo (cache miss path)")
+					}
 				}
 
 				mutex.Lock()
```

## #2 Emit the dropped Find error text on the GetRates cache-miss path (code, proposed)
- service: hotel rate
- why: On the GetRates cache-miss path the Find error is logged with `Msgf("Failed get rate data: ", err)` where the %s verb has no argument, so the actual error text is dropped from the journal. When rates come back incomplete after a memcached miss, the log cannot say why. This is a log-string-only change (the err variable and control flow are unchanged) that records the real error plus the hotel id, helping diagnose intermittent incomplete rate results.

```diff
diff --git a/services/rate/server.go b/services/rate/server.go
--- a/services/rate/server.go
+++ b/services/rate/server.go
@@ -146,7 +146,7 @@
 				collection := s.MongoClient.Database("rate-db").Collection("inventory")
 				curr, err := collection.Find(context.TODO(), bson.D{})
 				if err != nil {
-					log.Error().Msgf("Failed get rate data: ", err)
+					log.Error().Str("hotelId", id).Msgf("Failed get rate data (Find): %s", err)
 				}
 
 				tmpRatePlans := make(RatePlans, 0)
```

## #3 Log real error text and loaded count in loadRecommendations (startup mongo read) (code, proposed)
- service: hotel recommendation
- why: Purely additive log output, no control-flow change: both existing Msgf calls use the format string 'Failed get hotels data: ' which has no format verb, so the error value they pass is silently dropped from the journal; this fixes the format verb to %v so the actual mongo error text is logged. It also logs the number of hotels loaded into the in-memory map at startup. If the startup Find fails, the service keeps running and answers every GetRecommendations with an empty HotelIds list; with the error text logged, 'empty recommendations' incidents become traceable to the mongo read in `journalctl -u hotel@recommendation`.

```diff
diff --git a/services/recommendation/server.go b/services/recommendation/server.go
--- a/services/recommendation/server.go
+++ b/services/recommendation/server.go
@@ -115,14 +115,15 @@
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
+		log.Error().Msgf("Failed get hotels data (Find error re-logged after All): %v", err)
 	}
+	log.Info().Msgf("Loaded %d hotels into recommendation cache", len(hotels))
 
 	profiles := make(map[string]Hotel)
 	for _, hotel := range hotels {
```

## #4 Add log lines for ignored CSV write/flush errors and early profile-cursor stop in report job (code, proposed)
- service: hotel report
- why: Purely additive logging, no behavior change: flush() ignores csv.Writer.Write and w.Error (lines 132-134) and the profile cursor never checks cur.Err (lines 105-110), so a disk/gzip failure mid-run ends with exit 0 and a truncated occupancy-YYYY-MM-DD.csv.gz that is only visible as a short row count; reservations for hotelIds missing from profile-db produce silently empty hotel columns (line 146). These error/warn lines let the Monitoring Agent diagnose corrupt or incomplete reports and missing-profile data from journalctl -u hotel-report.

```diff
diff --git a/cmd/report/main.go b/cmd/report/main.go
--- a/cmd/report/main.go
+++ b/cmd/report/main.go
@@ -108,6 +108,9 @@
 			profiles[p.Id] = p
 		}
 	}
+	if err := cur.Err(); err != nil {
+		log.Error().Msgf("reading profiles stopped early: %v", err)
+	}
 	log.Info().Msgf("loaded %d hotel profiles", len(profiles))
 
 	name := filepath.Join(dir, "occupancy-"+time.Now().UTC().Format("2006-01-02")+".csv.gz")
@@ -129,9 +132,14 @@
 	rows := make([]row, 0, batch)
 	flush := func() {
 		for _, r := range rows {
-			w.Write([]string{r.R.HotelId, r.P.Name, r.Summary, r.P.Address.City, r.R.CustomerName, r.R.InDate, r.R.OutDate, strconv.Itoa(r.R.Number)})
+			if err := w.Write([]string{r.R.HotelId, r.P.Name, r.Summary, r.P.Address.City, r.R.CustomerName, r.R.InDate, r.R.OutDate, strconv.Itoa(r.R.Number)}); err != nil {
+				log.Error().Msgf("write report row failed: %v", err)
+			}
 		}
 		w.Flush()
+		if err := w.Error(); err != nil {
+			log.Error().Msgf("flush report failed, output may be truncated: %v", err)
+		}
 		total += len(rows)
 		batches++
 		log.Info().Msgf("batch %d done, %d reservations so far", batches, total)
@@ -144,6 +152,9 @@
 			continue
 		}
 		p := profiles[r.HotelId]
+		if p.Id == "" {
+			log.Warn().Msgf("reservation without profile, hotel columns empty: hotelId=%s", r.HotelId)
+		}
 		rows = append(rows, row{R: r, P: p, Summary: fmt.Sprintf("%s, %s %s, %s %s, %s. %s", p.Name, p.Address.StreetNumber, p.Address.StreetName, p.Address.City, p.Address.PostalCode, p.PhoneNumber, p.Description)})
 		if len(rows) >= batch {
 			flush()
```

## #5 Log the dropped mongo Find/decode errors with hotelId/date context in MakeReservation and CheckAvailability (code, proposed)
- service: hotel reservation
- why: Both RPCs log mongo Find/decode errors with Msgf format strings that contain no %v and pass the error only as a positional arg, so zerolog drops the actual error text (same defect class as the hotel rate service). The error is only relevant on the cache-miss path (MakeReservation per-night count query, CheckAvailability capacity + per-night queries); when it fires the operator sees "Failed get reservation data: " with no cause and no hotel/date context, making it impossible to tell whether it was a connectivity issue, a wrong filter, or a decode failure. Adding %v plus hotelId/date context makes intermittent booking or availability failures diagnosable from journalctl -u hotel@reservation.

```diff
diff --git a/services/reservation/server.go b/services/reservation/server.go
--- a/services/reservation/server.go
+++ b/services/reservation/server.go
@@ -135,7 +135,7 @@
 			filter := bson.D{{"hotelId", hotelId}, {"inDate", indate}, {"outDate", outdate}}
 			curr, err := resCollection.Find(context.TODO(), filter)
 			if err != nil {
-				log.Error().Msgf("Failed get reservation data: ", err)
+				log.Error().Str("hotelId", hotelId).Str("inDate", indate).Str("outDate", outdate).Msgf("Failed get reservation data: %v", err)
 			}
 			curr.All(context.TODO(), &reserve)
 			if err != nil {
@@ -270,11 +270,11 @@
 		capMongoSpan.SetTag("span.kind", "client")
 		curr, err := numCollection.Find(context.TODO(), bson.D{{"$in", queryMissKeys}})
 		if err != nil {
-			log.Error().Msgf("Failed get reservation number data: ", err)
+			log.Error().Strs("queryMissKeys", queryMissKeys).Msgf("Failed get reservation number data: %v", err)
 		}
 		curr.All(context.TODO(), &nums)
 		if err != nil {
-			log.Error().Msgf("Failed get reservation number data: ", err)
+			log.Error().Strs("queryMissKeys", queryMissKeys).Msgf("Failed decode reservation number data: %v", err)
 		}
 		capMongoSpan.Finish()
 		if err != nil {
@@ -368,7 +368,7 @@
 					reserveMongoSpan.SetTag("span.kind", "client")
 					curr, err := resCollection.Find(context.TODO(), filter)
 					if err != nil {
-						log.Error().Msgf("Failed get reservation data: ", err)
+						log.Error().Str("hotelId", queryItem["hotelId"]).Str("startDate", queryItem["startDate"]).Str("endDate", queryItem["endDate"]).Msgf("Failed get reservation data: %v", err)
 					}
 					curr.All(context.TODO(), &reserve)
 					if err != nil {
```

## #6 review: include error text in GetReviews error logs (Msgf missing %v) (code, proposed)
- service: hotel review
- why: Three log.Error().Msgf calls in GetReviews pass err as an argument but the format string has no %v, so the actual error text (mongo Find failure, decode failure, json.Marshal failure) never reaches the journal - only a fixed label. Fixing the format strings to include the error and the hotelId (log-only change, no control flow change) helps diagnose intermittent empty/wrong review lists via journalctl -u hotel@review. Note: the cursor's All() return value is still discarded (separate issue, not touched here).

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
+				log.Error().Msgf("Failed get hotels data for hotel [%v]: %v", hotelId, err)
 			}
 
 			for _, reviewHelper := range reviewHelpers {
@@ -156,7 +156,7 @@
 
 			reviewJson, err := json.Marshal(reviews)
 			if err != nil {
-				log.Error().Msgf("Failed to marshal hotel [id: %v] with err:", hotelId, err)
+				log.Error().Msgf("Failed to marshal reviews for hotel [id: %v]: %v", hotelId, err)
 			}
 			memcStr := string(reviewJson)
```

## #7 Log root-cause error and request context in Search/Nearby on geo/rate failures (code, proposed)
- service: hotel search
- why: Nearby returns the raw downstream error to the caller and logs nothing at the failure site, so the only journal line is the shared interceptor's generic 'request failed' (method + code) with no error text, no hotel-ids and no lat/lon/dates. This makes it impossible to tell whether a failed search came from geo.Nearby (vps2:8083) or rate.GetRates (vps2:8084), or why (timeout, empty id list). Logging the cause plus the request context at both return sites lets the Monitoring Agent pinpoint the failing downstream call per request.

```diff
diff --git a/services/search/server.go b/services/search/server.go
--- a/services/search/server.go
+++ b/services/search/server.go
@@ -137,6 +137,12 @@
 		Lon: req.Lon,
 	})
 	if err != nil {
+		log.Error().
+			Str("lat", fmt.Sprintf("%f", req.Lat)).
+			Str("lon", fmt.Sprintf("%f", req.Lon)).
+			Str("inDate", req.InDate).
+			Str("outDate", req.OutDate).
+			Msgf("geo.Nearby failed: %v", err)
 		return nil, err
 	}
 
@@ -151,6 +157,11 @@
 		OutDate:  req.OutDate,
 	})
 	if err != nil {
+		log.Error().
+			Int("hotelCount", len(nearby.HotelIds)).
+			Str("inDate", req.InDate).
+			Str("outDate", req.OutDate).
+			Msgf("rate.GetRates failed: %v", err)
 		return nil, err
 	}
```

## #8 Fix dropped error text in loadUsers mongo error logs (code, proposed)
- service: hotel user
- why: loadUsers (services/user/server.go:109) logs startup mongo errors with `Msgf("Failed get users data: ", err)` — the format string has no %v, so the actual error (connection, auth, or decode failure) is silently dropped from the log. The user service loads its in-memory credential map ONLY at startup, so a failed/empty load directly degrades every login (CheckUser) request; without the error text the root cause of "logins suddenly fail" cannot be diagnosed. This is the same missing-%v bug already flagged in reservation (suggestion 5) and review (suggestion 6).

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
+		log.Error().Msgf("Failed get users data: %v", err)
 	}
 
 	res := make(map[string]string)
```
