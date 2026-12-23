# Strømligning

[Strømligning](https://stromligning.dk) publishes the Danish spot prices (DK1 and DK2) and the tariffs and tax that come on top of them. GE-Spot uses it as a price source like the others, and can add the tariffs of your grid company.

## Supplier ID

The supplier ID is optional. With the ID of your grid company, GE-Spot adds this to the price:

| Part | Field in the API |
|------|------------------|
| Grid tariff of your grid company | `distribution` |
| Tariffs of Energinet | `transmission` |
| Electricity tax | `electricityTax` |

- They are added to the spot price of whichever source is active, so the price does not jump when GE-Spot falls back to another source.
- They replace **Additional Tariff** and **Energy Tax** from the options, so nothing counts twice. Those two settings count as before when there is no ID, when the ID is not one of your price area, or until Strømligning has answered.
- They are without VAT, so set the **VAT Rate** too.
- Strømligning must be one of the selected sources, at any priority. GE-Spot fetches the tariffs once a day.

## Grid companies

The list as of December 23, 2026. The ID must belong to your price area.

| ID | Name | Price area |
|----|------|------------|
| `aal_el-net_c` | Aal El-Net A M B A | DK1 |
| `dinel_c` | Dinel C | DK1 |
| `el-net_kongerslev` | El-net Kongerslev | DK1 |
| `elinor` | Elinord A/S | DK1 |
| `elnet_midt_c` | Elnet midt C | DK1 |
| `flow_elnet` | Flow Elnet | DK1 |
| `forsyning_elnet` | Forsyning Elnet A/S | DK1 |
| `gev_elnet_c` | Grindsted Elnet A/S - GEV | DK1 |
| `hammel_elforsyning_net_as` | Hammel Elforsyning Net A/S | DK1 |
| `hjerting_transformatorforening` | Hjerting Transformatorforening | DK1 |
| `hurup_elvrk_net_c` | Hurup Elværk Net C | DK1 |
| `ikast_el_net_as_c` | Ikast El Net A/S | DK1 |
| `kimbrer_c` | Kimbrer Elnet C | DK1 |
| `konstant_c` | Konstant C - 151 | DK1 |
| `konstant_c_245` | Konstant Net - 245 | DK1 |
| `l-net` | L-Net | DK1 |
| `laesoe_elnet_c` | Læsø Elnet A/S | DK1 |
| `midtfyns_c` | Midtfyns Elforsyning A.m.b.A | DK1 |
| `n1_344` | N1 A/S - 344 | DK1 |
| `n1_c` | N1 C | DK1 |
| `netselskabet_elvaerk_331_c` | Netselskabet Elværk A/S | DK1 |
| `netselskabet_elvaerk_c` | Netselskabet Elværk C - Udgået | DK1 |
| `noe_net` | Nordvestjysk Elforsyning (NOE Net) | DK1 |
| `nord_energi_net` | Nord Energi Net | DK1 |
| `rah_c` | RAH C | DK1 |
| `ravdex` | Ravdex | DK1 |
| `sunds_net` | Sunds Net A.m.b.a | DK1 |
| `tarm_elværk_net_as` | Tarm Elværk Net A/S | DK1 |
| `trefor_el-net_c` | Trefor El-net C | DK1 |
| `veksel` | Veksel C | DK1 |
| `videbaek_elnet_c` | Videbæk Elnet A/S | DK1 |
| `vores_elnet` | Vores Elnet C | DK1 |
| `cerius_c` | Cerius C | DK2 |
| `elektrus_c` | Elektrus C | DK2 |
| `nke-elnet` | NKE-Elnet | DK2 |
| `radius_c` | Radius C | DK2 |
| `trefor_el-net_oest_c` | TREFOR El-net Øst A/S | DK2 |
| `zeanet` | Zeanet | DK2 |

The current list:

```bash
curl https://stromligning.dk/api/suppliers
```
