// Run the whole suite far from UTC (+13 in December). Time handling that quietly depends on the
// machine being in UTC would otherwise pass here and show wrong close times to everyone else.
export default function setup() {
  process.env.TZ = 'Pacific/Auckland';
}
