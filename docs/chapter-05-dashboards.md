# Chapter 5: Dashboards and Charts

[Previous: Configuration](chapter-04-configuration.md) | [Index](00-index.md) | [Next: Using the AI Assistant](chapter-06-ai-assistant.md)

## 5.1 Employees on SamarthX : Goa State

Dashboard ID 1. Source: `employee_db`.

![Employees on SamarthX dashboard](images/employee-dashboard.png)

*Employees on SamarthX dashboard*

| ID | Chart | Type | Shows |
|---|---|---|---|
| 18 | Total Employees | Big number with trend | Distinct employees |
| 4 | Regular Teacher | Big number | Distinct regular teachers |
| 5 | Non-Regular Teacher | Big number | Distinct non-regular teachers |
| 6 | Gender Distribution | Pie | Employees by gender |
| 11 | Social Category Distribution | Pie | Employees by social category |
| 22 | Teaching & Non Teaching Staff | Pie | Employees by type |
| 20 | Teaching Experience by Gender | Bar | Teaching staff by experience and gender |
| 21 | Non-Teaching Experience by Gender | Bar | Non-teaching staff by experience and gender |
| 25 | Associated School Staff Count | Table | Staff per school |
| 26 | Teacher's Designation | Table | Teachers per designation |

The employee charts use a virtual dataset that joins `goa.employees` with `goa.employee_school_associations`. Teacher's Designation uses the separate `Teaching_staff_designation` dataset.

## 5.2 SamarthX School Onboarding: Goa

Dashboard ID 2. Source: `org_db`, table `goa.schools`.

![SamarthX School Onboarding dashboard](images/school-dashboard.png)

*SamarthX School Onboarding dashboard*

| ID | Chart | Type | Shows |
|---|---|---|---|
| 23 | Total Schools Onboarded | Big number | Number of schools |
| 27 | School Onboarding timeline | Line | Schools onboarded over time |
| 28 | Type of Schools | Pie | Schools by type |
| 29 | Schools Management Type | Pie | Schools by management type |
| 16 | School Type with Level | Bar | School type by education level |
| 17 | School Management Type by Education Level | Bar | Management type by education level |

## 5.3 Data rules

Use these rules when building charts or checking figures. They come from the query engine, the text-to-SQL prompt and the schema notes.

| Rule | Detail |
|---|---|
| Active employees | `deleted_at IS NULL` |
| Active schools | `deleted_at IS NULL AND is_archived = false` |
| Gender | Stored inconsistently; compare with `TRIM(UPPER(gender))` |
| Invalid gender values | Exclude `1-Male`, `2-Female`, `ST`, `SC`, `General`, `OBC` |
| Test schools | Exclude `DHE - TEST`, `PRADNYA DHE TEST SCHOOL`, `SIYA TEST SCHOOL`, `SAMARTHX TEST SCHOOL` |
| Employee types | `TEACHING STAFF`, `NON-TEACHING STAFF`, `VOCATIONAL TEACHER` |
| Virtual columns | `gender_clean`, `experience_bucket`, `associated_school` and `subject` are not columns of the physical employee table |

## 5.4 Data model

```mermaid
erDiagram
    EMPLOYEES ||--o{ EMPLOYEE_SCHOOL_ASSOCIATIONS : has
    EMPLOYEES {
        uuid id
        text employee_user_id
        text gender
        text social_category
        text employee_type
        text nature_of_appointment
        date date_of_joining_service
        timestamptz deleted_at
    }
    EMPLOYEE_SCHOOL_ASSOCIATIONS {
        uuid employee_id
        text associated_school
        text subject
        text association_type
    }
    SCHOOLS {
        text id
        text udise_code
        text school_name
        text school_type
        text school_management_type
        text school_level
        boolean is_archived
        timestamptz created_at
        timestamptz deleted_at
    }
```

The diagram shows the main columns only. `SCHOOLS` is in `org_db`. The other tables are in `employee_db`.
