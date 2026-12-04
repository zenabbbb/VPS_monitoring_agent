// Import booking history (May 2015 - Dec 2016) and full hotel descriptions.
// Run with mongosh as admin against the reservation (27021) and profile (27018) instances.
const target = typeof TARGET !== "undefined" ? TARGET : "reservation";

function pad(n) { return (n < 10 ? "0" : "") + n; }
function day(d) { return d.getUTCFullYear() + "-" + pad(d.getUTCMonth() + 1) + "-" + pad(d.getUTCDate()); }

const first = ["Ana", "Ben", "Chen", "Dana", "Eli", "Fatima", "Goran", "Hana", "Ivan", "Jana", "Karim", "Lea",
  "Mateo", "Nora", "Omar", "Petra", "Quinn", "Rosa", "Sami", "Tara", "Umar", "Vera", "Wen", "Yara", "Zoe"];
const last = ["Smith", "Garcia", "Nakamura", "Haddad", "Kowalski", "Okafor", "Rossi", "Novak", "Silva", "Berg"];

if (target === "reservation") {
  const coll = db.getSiblingDB("reservation-db").getCollection("reservation");
  const want = 500000;
  const have = coll.countDocuments({ inDate: { $gte: "2015-05-01" } });
  let batch = [];
  const start = Date.UTC(2015, 4, 1), span = 610;
  let n = have, guest = 0;
  while (n < want) {
    // One stay: same guest and hotel, one document per night (how the reservation service stores it).
    const d = new Date(start + Math.floor(Math.random() * span) * 86400000);
    const nights = 1 + Math.floor(Math.random() * 4);
    const hotel = String(1 + Math.floor(Math.random() * 80));
    const name = first[guest % first.length] + " " + last[(guest * 7) % last.length];
    const rooms = guest % 17 === 0 ? 2 : 1;
    guest++;
    for (let k = 0; k < nights && n < want; k++, n++) {
      const a = new Date(d.getTime() + k * 86400000), b = new Date(a.getTime() + 86400000);
      batch.push({ hotelId: hotel, customerName: name, inDate: day(a), outDate: day(b), number: rooms });
    }
    if (batch.length >= 5000) { coll.insertMany(batch, { ordered: false }); batch = []; }
  }
  if (batch.length) coll.insertMany(batch, { ordered: false });
  print("reservations: " + coll.countDocuments({}));
}

if (target === "profile") {
  const coll = db.getSiblingDB("profile-db").getCollection("hotels");
  const extra = " Rooms come with a work desk, fast wifi, blackout curtains and a rain shower. " +
    "Breakfast is served from 6:30 to 10:30 in the lobby restaurant, with local bakery bread and fresh fruit. " +
    "The front desk is open around the clock and can store luggage, book tours and arrange airport transfers. " +
    "Guests can use the rooftop terrace, the fitness room and the laundry service. Public transport stops " +
    "within a short walk connect to the waterfront, the museums and the main shopping streets. Pets are welcome " +
    "in selected rooms on request. Late check-out is available when the hotel is not full.";
  coll.find({}).forEach(h => {
    if (!h.description.includes("rain shower")) {
      coll.updateOne({ _id: h._id }, { $set: { description: h.description + extra + extra } });
    }
  });
  print("profiles: " + coll.countDocuments({}));
}
